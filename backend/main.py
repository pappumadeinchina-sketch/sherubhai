"""FastAPI Orchestrator application: REST API, WebSockets, streaming transfers, and UI static serving."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent_template import (
    render_agent_script,
    render_connect_bat,
    render_install_startup_ps1,
    render_uninstall_startup_ps1,
)
from .b2_storage import b2_client
from .config import (
    ALLOWED_EXTENSIONS,
    FRONTEND_DIST_DIR,
    SKIP_DIR_NAMES,
    SKIP_FILE_PATTERNS,
    SKIP_WINDOWS_PATHS,
    TEMP_DIR,
    VAULT_DIR,
    detect_lan_ips,
    ensure_data_dirs,
    load_config,
    rotate_token,
    save_config,
)
from .db import InventoryDB, get_base_name, normalize_win_path
from .hub import NodeHub
from .transfers import TransferManager

# Restore persistent config & SQLite DB from Backblaze B2 on fresh Render container boot
b2_client.restore_state_if_missing()

db = InventoryDB()
transfers = TransferManager(db)
hub = NodeHub(db, transfers)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_data_dirs()
    db.mark_all_offline_on_boot()
    cfg = load_config()
    watchdog = asyncio.create_task(hub.watchdog_loop(int(cfg.get("heartbeat_timeout_sec", 18))))
    b2_sync = asyncio.create_task(hub.b2_state_sync_loop(45))
    try:
        yield
    finally:
        watchdog.cancel()
        b2_sync.cancel()
        await hub.sync_db_to_b2_once()
        db.close()


app = FastAPI(title="Asset Inventory & Node Backup Orchestrator", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_token_or_401(token: str | None) -> str:
    cfg = load_config()
    expected = cfg["auth_token"]
    if not token or token != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing node pairing token")
    return expected


def verify_agent_request(request: Request, token_q: str | None = None) -> None:
    tok = request.headers.get("X-Node-Token") or token_q
    verify_token_or_401(tok)


# ------------------------------------------------------------------
# Request schemas
# ------------------------------------------------------------------


class ScanBatchPayload(BaseModel):
    scan_gen: int = 0
    dirs: list[str] = Field(default_factory=list)
    files: list[dict[str, Any]] = Field(default_factory=list)
    progress: dict[str, Any] | None = None


class ScanStartPayload(BaseModel):
    drives: list[dict[str, Any]] | None = None
    progress: dict[str, Any] | None = None


class DriveCompletePayload(BaseModel):
    drive: str
    scan_gen: int = 0
    progress: dict[str, Any] | None = None


class ScanCompletePayload(BaseModel):
    status: str = "completed"
    scan_gen: int = 0
    progress: dict[str, Any] | None = None


class StageItemRef(BaseModel):
    hostname: str
    path: str
    name: str | None = None
    ext: str | None = None
    size: int | None = None


class StageBatchRequest(BaseModel):
    items: list[StageItemRef]
    auto_vault: bool = False


class ZipDownloadRequest(BaseModel):
    items: list[StageItemRef]


class CreateNoteRequest(BaseModel):
    dir_path: str
    filename: str
    content: str
    append_timestamp: bool = False


class ScanCommandRequest(BaseModel):
    drive: str | None = None


class SettingsUpdateRequest(BaseModel):
    skip_entire_windows_dir: bool | None = None
    skip_app_and_program_dirs: bool | None = None


class RunCmdRequest(BaseModel):
    command: str
    cwd: str | None = None
    timeout_sec: int = Field(default=30, ge=3, le=120)


# ------------------------------------------------------------------
# Agent scripts & onboarding endpoints
# ------------------------------------------------------------------


@app.get("/api/system/info")
async def get_system_info(request: Request) -> dict[str, Any]:
    cfg = load_config()
    lan_ips = detect_lan_ips()
    host_header = request.headers.get("host", "127.0.0.1:8000")
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    port = cfg.get("port", 8000)
    if ":" in host_header:
        port_str = host_header.rsplit(":", 1)[1]
        if port_str.isdigit():
            port = int(port_str)
    candidate_urls = [f"{scheme}://{host_header}"]
    for ip in lan_ips:
        u = f"http://{ip}:{port}"
        if u not in candidate_urls:
            candidate_urls.append(u)
    local_url = f"http://127.0.0.1:{port}"
    if local_url not in candidate_urls:
        candidate_urls.append(local_url)

    return {
        "token": cfg["auth_token"],
        "lan_ips": lan_ips,
        "recommended_urls": candidate_urls,
        "allowed_extensions": ALLOWED_EXTENSIONS,
        "skip_windows_paths": SKIP_WINDOWS_PATHS,
        "skip_dir_names": SKIP_DIR_NAMES,
        "skip_file_patterns": SKIP_FILE_PATTERNS,
        "skip_entire_windows_dir": bool(cfg.get("skip_entire_windows_dir", True)),
        "skip_app_and_program_dirs": bool(cfg.get("skip_app_and_program_dirs", True)),
        "b2": b2_client.status_summary(),
    }


@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    return {"ok": True, "b2": b2_client.status_summary()}


@app.post("/api/system/rotate-token")
async def post_rotate_token() -> dict[str, str]:
    new_tok = rotate_token()
    db.log_activity("system", "token", "Rotated node pairing token", "ok")
    return {"token": new_tok}


@app.post("/api/system/settings")
async def post_update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
    cfg = load_config()
    if payload.skip_entire_windows_dir is not None:
        cfg["skip_entire_windows_dir"] = payload.skip_entire_windows_dir
    if payload.skip_app_and_program_dirs is not None:
        cfg["skip_app_and_program_dirs"] = payload.skip_app_and_program_dirs
    save_config(cfg)
    return {
        "skip_entire_windows_dir": bool(cfg.get("skip_entire_windows_dir", True)),
        "skip_app_and_program_dirs": bool(cfg.get("skip_app_and_program_dirs", True)),
    }


@app.get("/agent.ps1")
async def download_agent_ps1(
    request: Request,
    token: str | None = Query(default=None),
    server: str | None = Query(default=None),
) -> PlainTextResponse:
    cfg = load_config()
    resolved_token = token or cfg["auth_token"]
    verify_token_or_401(resolved_token)
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("host", "127.0.0.1:8000")
    resolved_server = (server or f"{scheme}://{host}").rstrip("/")
    body = render_agent_script(
        default_server_url=resolved_server,
        default_token=resolved_token,
        skip_entire_windows=bool(cfg.get("skip_entire_windows_dir", True)),
        skip_app_and_program_dirs=bool(cfg.get("skip_app_and_program_dirs", True)),
    )
    return PlainTextResponse(
        content=body,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="connect-node.ps1"'},
    )


@app.get("/connect.bat")
async def download_connect_bat(
    request: Request,
    token: str | None = Query(default=None),
    server: str | None = Query(default=None),
) -> PlainTextResponse:
    cfg = load_config()
    resolved_token = token or cfg["auth_token"]
    verify_token_or_401(resolved_token)
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("host", "127.0.0.1:8000")
    resolved_server = (server or f"{scheme}://{host}").rstrip("/")
    body = render_connect_bat(resolved_server, resolved_token)
    return PlainTextResponse(
        content=body,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="connect-node.bat"'},
    )


@app.get("/install-startup.ps1")
async def download_install_startup_ps1(
    request: Request,
    token: str | None = Query(default=None),
    server: str | None = Query(default=None),
) -> PlainTextResponse:
    cfg = load_config()
    resolved_token = token or cfg["auth_token"]
    verify_token_or_401(resolved_token)
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("host", "127.0.0.1:8000")
    resolved_server = (server or f"{scheme}://{host}").rstrip("/")
    body = render_install_startup_ps1(resolved_server, resolved_token)
    return PlainTextResponse(
        content=body,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="install-startup.ps1"'},
    )


@app.get("/uninstall-startup.ps1")
async def download_uninstall_startup_ps1() -> PlainTextResponse:
    return PlainTextResponse(
        content=render_uninstall_startup_ps1(),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="uninstall-startup.ps1"'},
    )


# ------------------------------------------------------------------
# Agent WebSocket & streaming ingestion endpoints
# ------------------------------------------------------------------


@app.websocket("/ws/agent")
async def ws_agent_endpoint(
    ws: WebSocket,
    token: str = Query(default=""),
    hostname: str = Query(default=""),
) -> None:
    cfg = load_config()
    if not token or token != cfg["auth_token"]:
        await ws.close(code=4001, reason="Invalid token")
        return

    await ws.accept()
    registered_host = hostname.strip()
    conn = None

    try:
        # Wait for hello message
        raw = await asyncio.wait_for(ws.receive_text(), timeout=15.0)
        hello = json.loads(raw)
        if hello.get("type") != "hello":
            await ws.close(code=4002, reason="Expected hello")
            return
        registered_host = str(hello.get("hostname") or registered_host or "UNKNOWN").strip()
        conn = await hub.register_agent(
            hostname=registered_host,
            ws=ws,
            os_info=str(hello.get("os_info") or ""),
            ps_version=str(hello.get("ps_version") or ""),
            local_ip=str(hello.get("local_ip") or (ws.client.host if ws.client else "")),
            drives=list(hello.get("drives") or []),
            scanning=bool(hello.get("scanning", False)),
        )
        while True:
            msg_text = await ws.receive_text()
            await hub.handle_agent_message(registered_host, conn, msg_text)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if conn is not None and registered_host:
            await hub.unregister_agent(registered_host, conn, "connection closed")


@app.post("/api/agent/scan-start")
async def agent_scan_start(
    request: Request,
    payload: ScanStartPayload,
    hostname: str = Query(...),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    verify_agent_request(request, token)
    gen = await asyncio.to_thread(db.begin_scan, hostname, payload.drives, payload.progress)
    node = await asyncio.to_thread(db.get_node, hostname)
    if node:
        await hub.broadcast_ui("node_status", node)
    return {"scan_gen": gen}


@app.post("/api/agent/scan-batch")
async def agent_scan_batch(
    request: Request,
    payload: ScanBatchPayload,
    hostname: str = Query(...),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    verify_agent_request(request, token)
    counts = await asyncio.to_thread(
        db.ingest_scan_batch,
        hostname,
        payload.scan_gen,
        payload.dirs,
        payload.files,
        payload.progress,
    )
    node = await asyncio.to_thread(db.get_node, hostname)
    await hub.broadcast_ui(
        "scan_delta",
        {
            "hostname": hostname,
            "new_files": counts["files"],
            "new_dirs": counts["dirs"],
            "file_count": node["file_count"] if node else 0,
            "dir_count": node["dir_count"] if node else 0,
            "total_bytes": node["total_bytes"] if node else 0,
            "scan_progress": payload.progress,
            "sample_files": payload.files[:10],
        },
    )
    return {"ok": True, **counts}


@app.post("/api/agent/drive-complete")
async def agent_drive_complete(
    request: Request,
    payload: DriveCompletePayload,
    hostname: str = Query(...),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    verify_agent_request(request, token)
    res = await asyncio.to_thread(db.finish_drive_scan, hostname, payload.drive, payload.scan_gen, True)
    if payload.progress is not None:
        await asyncio.to_thread(db.update_heartbeat, hostname, None, payload.progress)
    node = await asyncio.to_thread(db.get_node, hostname)
    if node:
        await hub.broadcast_ui("node_status", node)
    return {"ok": True, **res}


@app.post("/api/agent/scan-complete")
async def agent_scan_complete(
    request: Request,
    payload: ScanCompletePayload,
    hostname: str = Query(...),
    token: str | None = Query(default=None),
) -> dict[str, Any]:
    verify_agent_request(request, token)
    await asyncio.to_thread(db.complete_scan, hostname, payload.status, None, payload.progress)
    node = await asyncio.to_thread(db.get_node, hostname)
    if node:
        await hub.broadcast_ui("node_status", node)
    asyncio.create_task(hub.sync_db_to_b2_once())
    return {"ok": True}


@app.post("/api/agent/transfers/{transfer_id}/chunk")
async def agent_transfer_chunk_in(
    transfer_id: str,
    request: Request,
    eof: int = Query(default=0),
    token: str | None = Query(default=None),
) -> dict[str, bool]:
    verify_agent_request(request, token)
    t = transfers.get_pull(transfer_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Unknown transfer_id")

    size_hdr = request.headers.get("X-File-Size")
    if size_hdr and size_hdr.isdigit():
        t.size = int(size_hdr)
    t.ready_event.set()

    try:
        async for chunk in request.stream():
            if chunk:
                await t.queue.put(chunk)
    except Exception as exc:
        t.error = str(exc)
        t.finished = True
        await t.queue.put(None)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if eof == 1:
        t.finished = True
        await t.queue.put(None)
    return {"ok": True}


@app.post("/api/agent/transfers/{transfer_id}/stream")
async def agent_transfer_stream_in(
    transfer_id: str,
    request: Request,
    token: str | None = Query(default=None),
) -> dict[str, bool]:
    verify_agent_request(request, token)
    t = transfers.get_pull(transfer_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Unknown transfer_id")

    size_hdr = request.headers.get("X-File-Size")
    if size_hdr and size_hdr.isdigit():
        t.size = int(size_hdr)
    t.ready_event.set()

    try:
        async for chunk in request.stream():
            if chunk:
                await t.queue.put(chunk)
    except Exception as exc:
        t.error = str(exc)
    finally:
        t.finished = True
        await t.queue.put(None)
    return {"ok": True}


@app.post("/api/agent/transfers/{transfer_id}/error")
async def agent_transfer_error_in(
    transfer_id: str,
    request: Request,
    token: str | None = Query(default=None),
) -> dict[str, bool]:
    verify_agent_request(request, token)
    t = transfers.get_pull(transfer_id)
    if t is None:
        return {"ok": True}
    try:
        data = await request.json()
        t.error = str(data.get("error") or "Transfer failed on agent")
    except Exception:
        t.error = "Transfer failed on agent"
    t.ready_event.set()
    await t.queue.put(None)
    return {"ok": True}


@app.get("/api/agent/transfers/{transfer_id}/download")
async def agent_transfer_download_out(
    transfer_id: str,
    request: Request,
    token: str | None = Query(default=None),
) -> FileResponse:
    verify_agent_request(request, token)
    t = transfers.get_push(transfer_id)
    if t is None or not t.temp_path.is_file():
        raise HTTPException(status_code=404, detail="Upload transfer not found")
    return FileResponse(path=str(t.temp_path), filename=t.filename, media_type="application/octet-stream")


# ------------------------------------------------------------------
# UI WebSocket & Dashboard API
# ------------------------------------------------------------------


@app.websocket("/ws/ui")
async def ws_ui_endpoint(ws: WebSocket) -> None:
    await hub.register_ui(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await hub.unregister_ui(ws)


@app.get("/api/nodes")
async def api_list_nodes() -> dict[str, Any]:
    nodes = await asyncio.to_thread(db.list_nodes)
    for n in nodes:
        n["online"] = hub.is_online(n["hostname"])
    return {"nodes": nodes}


@app.get("/api/nodes/{hostname}")
async def api_get_node(hostname: str) -> dict[str, Any]:
    node = await asyncio.to_thread(db.get_node, hostname)
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found")
    node["online"] = hub.is_online(hostname)
    return {"node": node}


@app.delete("/api/nodes/{hostname}")
async def api_delete_node(hostname: str) -> dict[str, bool]:
    if hub.is_online(hostname):
        raise HTTPException(status_code=409, detail="Cannot remove an online node while connected")
    db.delete_node(hostname)
    await hub.broadcast_ui("node_removed", {"hostname": hostname})
    return {"ok": True}


@app.post("/api/nodes/{hostname}/scan")
async def api_start_node_scan(hostname: str, payload: ScanCommandRequest | None = None) -> dict[str, Any]:
    if not hub.is_online(hostname):
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline")
    cmd: dict[str, Any] = {"type": "start_scan"}
    if payload and payload.drive:
        cmd["drive"] = payload.drive
    res = await hub.request_rpc(hostname, cmd, timeout=15.0)
    if res.get("status") == "error":
        raise HTTPException(status_code=400, detail=res.get("error") or "Scan failed to start")
    return {"ok": True, **res}


@app.post("/api/nodes/{hostname}/scan/stop")
async def api_stop_node_scan(hostname: str) -> dict[str, Any]:
    if not hub.is_online(hostname):
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline")
    res = await hub.request_rpc(hostname, {"type": "stop_scan"}, timeout=10.0)
    return {"ok": True, **res}


@app.get("/api/nodes/{hostname}/tree")
async def api_get_node_tree(
    hostname: str,
    parent: str = Query(default=""),
    only_with_docs: bool = Query(default=False),
) -> dict[str, Any]:
    if await asyncio.to_thread(db.get_node, hostname) is None:
        raise HTTPException(status_code=404, detail="Node not found")
    return await asyncio.to_thread(db.get_node_tree, hostname, parent, only_with_docs)


@app.get("/api/nodes/{hostname}/dirs")
async def api_search_node_dirs(
    hostname: str,
    q: str = Query(default=""),
    limit: int = Query(default=80, ge=1, le=300),
) -> dict[str, Any]:
    dirs = await asyncio.to_thread(db.search_directories, hostname, q, limit)
    return {"directories": dirs}


@app.get("/api/files")
async def api_query_files(
    hostname: str | None = Query(default=None),
    q: str = Query(default=""),
    ext: str = Query(default=""),
    drive: str = Query(default=""),
    notes_only: bool = Query(default=False),
    limit: int = Query(default=150, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        db.query_files,
        hostname,
        q,
        ext,
        drive,
        notes_only,
        limit,
        offset,
    )


# ------------------------------------------------------------------
# Direct Download, Upload, and Custom .txt Note Creation
# ------------------------------------------------------------------


@app.get("/api/nodes/{hostname}/download")
async def api_download_single_file(hostname: str, path: str = Query(...)) -> Response:
    norm = normalize_win_path(path)
    fname = get_base_name(norm) or "download.bin"
    mime, _ = mimetypes.guess_type(fname)
    media_type = mime or "application/octet-stream"
    encoded_name = quote(fname)

    # 1. Check Server Vault / Backblaze B2 cache if node is offline
    f_rec = await asyncio.to_thread(db.get_file, hostname, norm)
    if not hub.is_online(hostname):
        if f_rec and f_rec.get("vault_file"):
            vref = str(f_rec["vault_file"])
            if vref.startswith("b2:") and b2_client.is_configured():
                b2_key = vref[3:]
                try:
                    chunk_iter, b2_size, b2_ct = await asyncio.to_thread(b2_client.open_download_stream, b2_key)
                except Exception as exc:
                    raise HTTPException(status_code=502, detail=f"Backblaze B2 download failed: {exc}") from exc
                db.log_activity(hostname, "download", f"Served {fname} from Backblaze B2 (node offline)", "ok")
                headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}"}
                if b2_size is not None:
                    headers["Content-Length"] = str(b2_size)
                return StreamingResponse(chunk_iter, media_type=media_type or b2_ct, headers=headers)
            vault_abs = VAULT_DIR / vref
            if vault_abs.is_file():
                db.log_activity(hostname, "download", f"Served {fname} from Server Vault (node offline)", "ok")
                return FileResponse(
                    path=str(vault_abs),
                    media_type=media_type,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}"},
                )
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline and file is not backed up in Vault/B2")

    # 2. Stream live from online node
    transfer = transfers.create_pull(hostname, norm)
    sent = await hub.send_agent_command(
        hostname,
        {"type": "pull_file", "transfer_id": transfer.transfer_id, "path": norm},
    )
    if not sent:
        transfers.cleanup_pull(transfer.transfer_id)
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline")

    try:
        await asyncio.wait_for(transfer.ready_event.wait(), timeout=45.0)
    except asyncio.TimeoutError:
        transfers.cleanup_pull(transfer.transfer_id)
        raise HTTPException(status_code=504, detail=f"Timed out waiting for {hostname} to stream {fname}")

    if transfer.error:
        err = transfer.error
        transfers.cleanup_pull(transfer.transfer_id)
        raise HTTPException(status_code=404, detail=err)

    db.log_activity(hostname, "download", f"Downloaded {fname} from {hostname}", "ok")

    async def body_iter():
        try:
            while True:
                chunk = await asyncio.wait_for(transfer.queue.get(), timeout=120.0)
                if chunk is None:
                    break
                yield chunk
        finally:
            transfers.cleanup_pull(transfer.transfer_id)

    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}"}
    if transfer.size is not None:
        headers["Content-Length"] = str(transfer.size)
    return StreamingResponse(body_iter(), media_type=media_type, headers=headers)


@app.post("/api/nodes/{hostname}/upload")
async def api_upload_file_to_node(
    hostname: str,
    request: Request,
    dir_path: str = Query(...),
    filename: str = Query(...),
    create_dir: bool = Query(default=True),
) -> dict[str, Any]:
    if not hub.is_online(hostname):
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline")

    safe_name = os.path.basename(unquote(filename).replace("\\", "/")).strip()
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid filename")

    norm_dir = normalize_win_path(unquote(dir_path))
    if not norm_dir:
        raise HTTPException(status_code=400, detail="Destination folder path is required")

    temp_id = uuid.uuid4().hex
    temp_path = TEMP_DIR / f"push_{temp_id}.bin"
    total_written = 0
    try:
        with temp_path.open("wb") as fp:
            async for chunk in request.stream():
                if chunk:
                    fp.write(chunk)
                    total_written += len(chunk)

        push = transfers.create_push(hostname, norm_dir, safe_name, temp_path, total_written)
        try:
            res = await hub.request_rpc(
                hostname,
                {
                    "type": "push_file",
                    "transfer_id": push.transfer_id,
                    "dir_path": norm_dir,
                    "filename": safe_name,
                    "size": total_written,
                    "create_dir": create_dir,
                },
                timeout=300.0,
            )
        finally:
            transfers.cleanup_push(push.transfer_id)

        if res.get("status") != "ok":
            raise HTTPException(status_code=500, detail=res.get("error") or "Upload failed on node")

        clean_dir = norm_dir.rstrip("\\")
        saved_path = str(res.get("path") or f"{clean_dir}\\{safe_name}")
        saved_size = int(res.get("size") or total_written)
        rec = db.record_single_file(hostname, saved_path, saved_size, time.time(), is_note=False)
        db.log_activity(hostname, "upload", f"Uploaded {safe_name} -> {saved_path}", "ok")
        await hub.broadcast_ui("file_added", {"hostname": hostname, "file": rec})
        return {"ok": True, "path": saved_path, "size": saved_size, "file": rec}
    except HTTPException:
        temp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/nodes/{hostname}/create-note")
async def api_create_note(hostname: str, payload: CreateNoteRequest) -> dict[str, Any]:
    if not hub.is_online(hostname):
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline")

    raw_name = payload.filename.strip()
    if not raw_name:
        raise HTTPException(status_code=400, detail="Filename is required")
    if any(sep in raw_name for sep in ("/", "\\", ":", "..")):
        raise HTTPException(status_code=400, detail="Filename must not contain path separators")
    safe_name = re.sub(r'[<>:"/\\|?*]', "_", raw_name)
    if not safe_name.lower().endswith(".txt"):
        safe_name += ".txt"

    norm_dir = normalize_win_path(payload.dir_path)
    if not norm_dir:
        raise HTTPException(status_code=400, detail="Target folder path is required")

    content = payload.content
    if payload.append_timestamp:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        content = f"[{stamp}]\r\n{content}"

    res = await hub.request_rpc(
        hostname,
        {
            "type": "write_note",
            "dir_path": norm_dir,
            "filename": safe_name,
            "content": content,
        },
        timeout=20.0,
    )
    if res.get("status") != "ok":
        raise HTTPException(status_code=500, detail=res.get("error") or "Failed to write .txt file on node")

    clean_dir = norm_dir.rstrip("\\")
    saved_path = str(res.get("path") or f"{clean_dir}\\{safe_name}")
    saved_size = int(res.get("size") or len(content.encode("utf-8")))
    rec = db.record_single_file(hostname, saved_path, saved_size, time.time(), is_note=True)
    db.log_activity(hostname, "note_created", f"Created {safe_name} in {norm_dir}", "ok")
    await hub.broadcast_ui("file_added", {"hostname": hostname, "file": rec})
    return {"ok": True, "path": saved_path, "size": saved_size, "file": rec}


@app.post("/api/nodes/{hostname}/cmd")
async def api_run_node_cmd(hostname: str, payload: RunCmdRequest) -> dict[str, Any]:
    if not hub.is_online(hostname):
        raise HTTPException(status_code=409, detail=f"Node {hostname} is offline")
    cmd_text = payload.command.strip()
    if not cmd_text:
        raise HTTPException(status_code=400, detail="Command cannot be empty")
    res = await hub.request_rpc(
        hostname,
        {
            "type": "run_cmd",
            "command": cmd_text,
            "cwd": (payload.cwd or "").strip(),
            "timeout_sec": payload.timeout_sec,
        },
        timeout=float(payload.timeout_sec) + 8.0,
    )
    db.log_activity(hostname, "cmd", f"Executed CMD: {cmd_text[:120]}", "ok" if res.get("exit_code") == 0 else "warn")
    return {
        "ok": True,
        "exit_code": int(res.get("exit_code", -1)),
        "duration_ms": int(res.get("duration_ms", 0)),
        "cwd": str(res.get("cwd") or ""),
        "stdout": str(res.get("stdout") or ""),
        "stderr": str(res.get("stderr") or ""),
    }


# ------------------------------------------------------------------
# Staging / Marking, Server Vault Backup, and Batch ZIP Downloads
# ------------------------------------------------------------------


@app.get("/api/staged")
async def api_list_staged(hostname: str | None = Query(default=None)) -> dict[str, Any]:
    items = db.list_staged(hostname=hostname)
    for it in items:
        it["node_online"] = hub.is_online(it["hostname"])
    return {"items": items}


@app.post("/api/staged")
async def api_add_staged(payload: StageBatchRequest) -> dict[str, Any]:
    raw_items = [it.model_dump() for it in payload.items]
    items = db.stage_items(raw_items, auto_vault=payload.auto_vault)
    if payload.auto_vault:
        hosts = {it["hostname"] for it in raw_items if hub.is_online(it["hostname"])}
        for h in hosts:
            hub.schedule_auto_vault(h)
    await hub.broadcast_ui("staged_updated", {"count": len(items)})
    return {"items": items}


@app.post("/api/staged/remove")
async def api_remove_staged(payload: StageBatchRequest) -> dict[str, Any]:
    items = db.unstage_items([it.model_dump() for it in payload.items])
    await hub.broadcast_ui("staged_updated", {"count": len(items)})
    return {"items": items}


@app.delete("/api/staged")
async def api_clear_staged(hostname: str | None = Query(default=None)) -> dict[str, bool]:
    db.clear_staged(hostname=hostname)
    await hub.broadcast_ui("staged_updated", {"count": 0})
    return {"ok": True}


@app.post("/api/staged/sync-vault")
async def api_sync_staged_vault(payload: StageBatchRequest) -> dict[str, Any]:
    """Mark items for Server Vault backup and pull online ones immediately."""
    raw_items = [it.model_dump() for it in payload.items]
    db.stage_items(raw_items, auto_vault=True)
    hosts = {it["hostname"] for it in raw_items if hub.is_online(it["hostname"])}
    for h in hosts:
        hub.schedule_auto_vault(h)
    return {"ok": True, "queued_hosts": list(hosts)}


@app.post("/api/nodes/download-zip")
async def api_start_zip_download(payload: ZipDownloadRequest) -> dict[str, Any]:
    if not payload.items:
        raise HTTPException(status_code=400, detail="No files selected for ZIP download")
    job = transfers.start_zip_job(hub, [{"hostname": i.hostname, "path": i.path} for i in payload.items])
    return {"job": job.to_dict()}


@app.get("/api/jobs/{job_id}")
async def api_get_zip_job(job_id: str) -> dict[str, Any]:
    job = transfers.zip_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="ZIP job not found")
    return {"job": job.to_dict()}


@app.get("/api/jobs/{job_id}/download")
async def api_download_zip_job(job_id: str) -> FileResponse:
    job = transfers.zip_jobs.get(job_id)
    if job is None or job.status != "ready" or not job.zip_path or not job.zip_path.is_file():
        raise HTTPException(status_code=404, detail="ZIP archive not ready")
    return FileResponse(
        path=str(job.zip_path),
        filename=f"marked-assets-{job_id[:6]}.zip",
        media_type="application/zip",
    )


@app.get("/api/activity")
async def api_get_activity(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
    return {"items": db.list_activity(limit=limit)}


# ------------------------------------------------------------------
# Backblaze B2 Direct Bucket Operations
# ------------------------------------------------------------------


@app.get("/api/b2/status")
async def api_b2_status() -> dict[str, Any]:
    summary = b2_client.status_summary()
    if not summary["configured"]:
        return {**summary, "connected": False, "error": "Set B2_KEY_ID, B2_APPLICATION_KEY, and B2_BUCKET_NAME environment variables."}
    try:
        await asyncio.to_thread(b2_client.authorize)
        return {**b2_client.status_summary(), "connected": True, "error": None}
    except Exception as exc:
        return {**b2_client.status_summary(), "connected": False, "error": str(exc)}


@app.get("/api/b2/files")
async def api_b2_list_files(prefix: str = Query(default=""), limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
    if not b2_client.is_configured():
        return {"configured": False, "files": []}
    try:
        files = await asyncio.to_thread(b2_client.list_files, prefix, limit)
        return {"configured": True, "bucket_name": b2_client.status_summary()["bucket_name"], "files": files}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/b2/upload")
async def api_b2_upload_file(
    request: Request,
    filename: str = Query(...),
    prefix: str = Query(default="uploads"),
) -> dict[str, Any]:
    if not b2_client.is_configured():
        raise HTTPException(status_code=400, detail="Backblaze B2 environment variables are not configured")

    safe_name = os.path.basename(unquote(filename).replace("\\", "/")).strip()
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid filename")

    clean_prefix = unquote(prefix).strip().strip("/\\").replace("\\", "/")
    b2_key = f"{clean_prefix}/{safe_name}" if clean_prefix else safe_name

    temp_path = TEMP_DIR / f"b2up_{uuid.uuid4().hex}_{safe_name}"
    total_written = 0
    try:
        with temp_path.open("wb") as fp:
            async for chunk in request.stream():
                if chunk:
                    fp.write(chunk)
                    total_written += len(chunk)

        res = await asyncio.to_thread(b2_client.upload_file, temp_path, b2_key)
        db.log_activity("b2", "upload", f"Uploaded {safe_name} to Backblaze B2 ({b2_key})", "ok")
        return {
            "ok": True,
            "file_name": res.get("fileName", b2_key),
            "file_id": res.get("fileId", ""),
            "size": int(res.get("contentLength") or total_written),
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        temp_path.unlink(missing_ok=True)


@app.get("/api/b2/download")
async def api_b2_download_file(key: str = Query(...)) -> StreamingResponse:
    if not b2_client.is_configured():
        raise HTTPException(status_code=400, detail="Backblaze B2 is not configured")
    clean_key = unquote(key).lstrip("/")
    fname = os.path.basename(clean_key) or "download.bin"
    mime, _ = mimetypes.guess_type(fname)
    try:
        chunk_iter, b2_size, b2_ct = await asyncio.to_thread(b2_client.open_download_stream, clean_key)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"}
    if b2_size is not None:
        headers["Content-Length"] = str(b2_size)
    return StreamingResponse(chunk_iter, media_type=mime or b2_ct, headers=headers)


@app.delete("/api/b2/file")
async def api_b2_delete_file(key: str = Query(...), file_id: str = Query(...)) -> dict[str, bool]:
    if not b2_client.is_configured():
        raise HTTPException(status_code=400, detail="Backblaze B2 is not configured")
    try:
        await asyncio.to_thread(b2_client.delete_file, unquote(key), file_id)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Static Frontend Serving (React Vite build)
# ------------------------------------------------------------------

if (FRONTEND_DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
async def serve_spa(full_path: str) -> Response:
    if full_path.startswith("api/") or full_path.startswith("ws/"):
        raise HTTPException(status_code=404, detail="Not found")
    candidate = FRONTEND_DIST_DIR / full_path
    if full_path and candidate.is_file():
        return FileResponse(str(candidate))
    index_file = FRONTEND_DIST_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(str(index_file))
    return PlainTextResponse(
        "Frontend build not found yet. Run `npm run build` inside frontend/.",
        status_code=200,
    )
