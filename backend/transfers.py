"""Streaming file transfer channels, Server Vault helper, and batch ZIP job builder."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .b2_storage import b2_client
from .config import TEMP_DIR, VAULT_DIR, ensure_data_dirs
from .db import get_base_name, normalize_win_path

if TYPE_CHECKING:
    from .db import InventoryDB
    from .hub import NodeHub

ALREADY_COMPRESSED_EXTS = {".mp4", ".jpg", ".jpeg", ".png", ".zip", ".gz"}


def sanitize_vault_relpath(hostname: str, win_path: str) -> Path:
    """Create a deterministic safe local path under VAULT_DIR for a node's file."""
    safe_host = "".join(c if c.isalnum() or c in "._-" else "_" for c in hostname)
    norm = normalize_win_path(win_path)
    digest = hashlib.sha256(norm.lower().encode("utf-8")).hexdigest()[:12]
    name = get_base_name(norm)
    safe_name = "".join(c if c.isalnum() or c in "._- ()[]" else "_" for c in name)
    return Path(safe_host) / f"{digest}_{safe_name}"


@dataclass
class PullTransfer:
    transfer_id: str
    hostname: str
    path: str
    filename: str
    ready_event: asyncio.Event = field(default_factory=asyncio.Event)
    queue: asyncio.Queue[bytes | None] = field(default_factory=lambda: asyncio.Queue(maxsize=24))
    size: int | None = None
    mime_type: str = "application/octet-stream"
    error: str | None = None
    finished: bool = False
    created_at: float = field(default_factory=time.time)


@dataclass
class PushTransfer:
    transfer_id: str
    hostname: str
    dir_path: str
    filename: str
    temp_path: Path
    size: int
    created_at: float = field(default_factory=time.time)


@dataclass
class ZipJob:
    job_id: str
    items: list[dict[str, str]]
    status: str = "queued"  # queued | packing | ready | error
    total: int = 0
    done: int = 0
    packed: int = 0
    skipped: list[dict[str, str]] = field(default_factory=list)
    current_file: str = ""
    zip_path: Path | None = None
    zip_bytes: int = 0
    error: str | None = None
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "total": self.total,
            "done": self.done,
            "packed": self.packed,
            "skipped": self.skipped,
            "current_file": self.current_file,
            "zip_bytes": self.zip_bytes,
            "error": self.error,
        }


class TransferManager:
    """Coordinates pull/push streaming channels and background ZIP archive creation."""

    def __init__(self, db: InventoryDB) -> None:
        ensure_data_dirs()
        self.db = db
        self.pulls: dict[str, PullTransfer] = {}
        self.pushes: dict[str, PushTransfer] = {}
        self.zip_jobs: dict[str, ZipJob] = {}
        self._vault_locks: set[tuple[str, str]] = set()

    def create_pull(self, hostname: str, path: str) -> PullTransfer:
        tid = uuid.uuid4().hex
        norm = normalize_win_path(path)
        fname = get_base_name(norm) or "download.bin"
        mime, _ = mimetypes.guess_type(fname)
        t = PullTransfer(
            transfer_id=tid,
            hostname=hostname,
            path=norm,
            filename=fname,
            mime_type=mime or "application/octet-stream",
        )
        self.pulls[tid] = t
        return t

    def get_pull(self, transfer_id: str) -> PullTransfer | None:
        return self.pulls.get(transfer_id)

    def cleanup_pull(self, transfer_id: str) -> None:
        self.pulls.pop(transfer_id, None)

    def create_push(self, hostname: str, dir_path: str, filename: str, temp_path: Path, size: int) -> PushTransfer:
        tid = uuid.uuid4().hex
        t = PushTransfer(
            transfer_id=tid,
            hostname=hostname,
            dir_path=normalize_win_path(dir_path),
            filename=filename,
            temp_path=temp_path,
            size=size,
        )
        self.pushes[tid] = t
        return t

    def get_push(self, transfer_id: str) -> PushTransfer | None:
        return self.pushes.get(transfer_id)

    def cleanup_push(self, transfer_id: str) -> None:
        t = self.pushes.pop(transfer_id, None)
        if t and t.temp_path.exists():
            try:
                t.temp_path.unlink()
            except OSError:
                pass

    async def pull_to_local_file(
        self, hub: NodeHub, hostname: str, win_path: str, dest_path: Path, timeout_start: float = 45.0
    ) -> int:
        """Pull a file from an online agent straight to a local path on the server."""
        transfer = self.create_pull(hostname, win_path)
        try:
            sent = await hub.send_agent_command(
                hostname,
                {
                    "type": "pull_file",
                    "transfer_id": transfer.transfer_id,
                    "path": transfer.path,
                },
            )
            if not sent:
                raise RuntimeError(f"Node {hostname} is offline")

            try:
                await asyncio.wait_for(transfer.ready_event.wait(), timeout=timeout_start)
            except asyncio.TimeoutError as exc:
                raise RuntimeError(f"Timed out waiting for {hostname} to start sending {transfer.filename}") from exc

            if transfer.error:
                raise RuntimeError(transfer.error)

            dest_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_dest = dest_path.with_suffix(dest_path.suffix + ".part")
            written = 0
            with tmp_dest.open("wb") as fp:
                while True:
                    chunk = await asyncio.wait_for(transfer.queue.get(), timeout=120.0)
                    if chunk is None:
                        break
                    fp.write(chunk)
                    written += len(chunk)

            if transfer.error:
                tmp_dest.unlink(missing_ok=True)
                raise RuntimeError(transfer.error)

            tmp_dest.replace(dest_path)
            return written
        finally:
            self.cleanup_pull(transfer.transfer_id)

    async def sync_item_to_vault(self, hub: NodeHub, hostname: str, win_path: str) -> str:
        """Pull a node file into Backblaze B2 (if configured) or local VAULT_DIR."""
        norm = normalize_win_path(win_path)
        key = (hostname, norm)
        if key in self._vault_locks:
            return ""
        self._vault_locks.add(key)
        try:
            self.db.set_staged_status(hostname, norm, "pulling", "")
            await hub.broadcast_ui("vault_progress", {"hostname": hostname, "path": norm, "status": "pulling"})

            rel = sanitize_vault_relpath(hostname, norm)
            if b2_client.is_configured():
                temp_pull = TEMP_DIR / f"b2vault_{uuid.uuid4().hex}_{get_base_name(norm)}"
                written = await self.pull_to_local_file(hub, hostname, norm, temp_pull)
                try:
                    # Clean structured key inside Backblaze B2 bucket
                    if len(norm) >= 3 and norm[1:3] == ":\\":
                        b2_sub = f"Drive_{norm[0].upper()}/{norm[3:].replace('\\', '/')}"
                    else:
                        b2_sub = norm.lstrip("\\").replace("\\", "/")
                    b2_key = f"vault/{hostname}/{b2_sub}"
                    await asyncio.to_thread(b2_client.upload_file, temp_pull, b2_key)
                finally:
                    temp_pull.unlink(missing_ok=True)
                stored_ref = f"b2:{b2_key}"
                label = "Backblaze B2"
            else:
                abs_dest = VAULT_DIR / rel
                written = await self.pull_to_local_file(hub, hostname, norm, abs_dest)
                stored_ref = rel.as_posix()
                label = "Server Vault"

            self.db.set_file_vault(hostname, norm, stored_ref)
            self.db.log_activity(hostname, "vault_sync", f"Backed up {get_base_name(norm)} to {label} ({written} bytes)", "ok")
            await hub.broadcast_ui(
                "vault_progress",
                {"hostname": hostname, "path": norm, "status": "cached", "vault_file": stored_ref},
            )
            return stored_ref
        except Exception as exc:
            err = str(exc)
            self.db.set_staged_status(hostname, norm, "error", err)
            await hub.broadcast_ui(
                "vault_progress",
                {"hostname": hostname, "path": norm, "status": "error", "error": err},
            )
            raise
        finally:
            self._vault_locks.discard(key)

    def start_zip_job(self, hub: NodeHub, items: list[dict[str, str]]) -> ZipJob:
        # Deduplicate items preserving order
        seen: set[tuple[str, str]] = set()
        clean_items: list[dict[str, str]] = []
        for it in items:
            h = str(it.get("hostname", "")).strip()
            p = normalize_win_path(str(it.get("path", "")))
            if h and p and (h, p) not in seen:
                seen.add((h, p))
                clean_items.append({"hostname": h, "path": p})

        job_id = uuid.uuid4().hex[:12]
        job = ZipJob(job_id=job_id, items=clean_items, status="packing", total=len(clean_items))
        self.zip_jobs[job_id] = job
        asyncio.create_task(self._run_zip_job(hub, job))
        return job

    async def _run_zip_job(self, hub: NodeHub, job: ZipJob) -> None:
        job_dir = TEMP_DIR / f"zip_{job.job_id}"
        job_dir.mkdir(parents=True, exist_ok=True)
        zip_path = TEMP_DIR / f"marked_assets_{job.job_id}.zip"
        used_arcnames: set[str] = set()

        def make_arcname(hostname: str, win_path: str) -> str:
            p = normalize_win_path(win_path)
            if len(p) >= 3 and p[1:3] == ":\\":
                drive_part = f"Drive_{p[0].upper()}"
                rel = p[3:].replace("\\", "/")
            else:
                drive_part = "Files"
                rel = p.lstrip("\\").replace("\\", "/")
            base = f"{hostname}/{drive_part}/{rel}"
            candidate = base
            idx = 1
            while candidate.lower() in used_arcnames:
                stem = Path(base).stem
                ext = Path(base).suffix
                parent = str(Path(base).parent).replace("\\", "/")
                candidate = f"{parent}/{stem}_{idx}{ext}"
                idx += 1
            used_arcnames.add(candidate.lower())
            return candidate

        try:
            with zipfile.ZipFile(zip_path, "w", allowZip64=True) as zf:
                for idx, item in enumerate(job.items):
                    hostname = item["hostname"]
                    win_path = item["path"]
                    fname = get_base_name(win_path)
                    job.current_file = f"{hostname}: {fname}"
                    await hub.broadcast_ui("zip_progress", job.to_dict())

                    local_src: Path | None = None
                    temp_pull: Path | None = None

                    # 1. Check Server Vault / Backblaze B2 cache first (works even if node is offline!)
                    f_rec = self.db.get_file(hostname, win_path)
                    if f_rec and f_rec.get("vault_file"):
                        vref = str(f_rec["vault_file"])
                        if vref.startswith("b2:") and b2_client.is_configured():
                            temp_pull = job_dir / f"b2_{idx}_{fname}"
                            try:
                                await asyncio.to_thread(b2_client.download_to_file, vref[3:], temp_pull)
                                local_src = temp_pull
                            except Exception:
                                temp_pull.unlink(missing_ok=True)
                                temp_pull = None
                        else:
                            candidate = VAULT_DIR / vref
                            if candidate.is_file():
                                local_src = candidate

                    # 2. Otherwise pull live from online node
                    if local_src is None:
                        if hub.is_online(hostname):
                            temp_pull = job_dir / f"item_{idx}_{fname}"
                            try:
                                await self.pull_to_local_file(hub, hostname, win_path, temp_pull)
                                local_src = temp_pull
                            except Exception as exc:
                                job.skipped.append({"hostname": hostname, "path": win_path, "reason": str(exc)})
                        else:
                            job.skipped.append(
                                {"hostname": hostname, "path": win_path, "reason": "Node is offline and not cached in Vault"}
                            )

                    if local_src and local_src.is_file():
                        arcname = make_arcname(hostname, win_path)
                        ext = Path(fname).suffix.lower()
                        comp = zipfile.ZIP_STORED if ext in ALREADY_COMPRESSED_EXTS else zipfile.ZIP_DEFLATED
                        await asyncio.to_thread(zf.write, local_src, arcname, compress_type=comp)
                        job.packed += 1

                    if temp_pull and temp_pull.exists():
                        try:
                            temp_pull.unlink()
                        except OSError:
                            pass

                    job.done = idx + 1
                    job.zip_bytes = zip_path.stat().st_size if zip_path.exists() else 0
                    await hub.broadcast_ui("zip_progress", job.to_dict())

            if job.packed == 0:
                job.status = "error"
                job.error = "No files could be packed (nodes may be offline or files unavailable)."
                zip_path.unlink(missing_ok=True)
            else:
                job.zip_path = zip_path
                job.zip_bytes = zip_path.stat().st_size
                job.status = "ready"
                job.current_file = ""
                self.db.log_activity(
                    "system",
                    "zip_download",
                    f"Packed {job.packed}/{job.total} marked file(s) ({job.zip_bytes} bytes)",
                    "ok",
                )
        except Exception as exc:
            job.status = "error"
            job.error = str(exc)
        finally:
            # Clean working directory
            if job_dir.exists():
                for p in job_dir.iterdir():
                    try:
                        p.unlink()
                    except OSError:
                        pass
                try:
                    job_dir.rmdir()
                except OSError:
                    pass
            await hub.broadcast_ui("zip_progress", job.to_dict())

    def prune_old_temp_files(self, max_age_sec: int = 3600) -> None:
        cutoff = time.time() - max_age_sec
        for jid, job in list(self.zip_jobs.items()):
            if job.created_at < cutoff:
                if job.zip_path and job.zip_path.exists():
                    try:
                        job.zip_path.unlink()
                    except OSError:
                        pass
                self.zip_jobs.pop(jid, None)
        for tid, p in list(self.pushes.items()):
            if p.created_at < cutoff:
                self.cleanup_push(tid)
