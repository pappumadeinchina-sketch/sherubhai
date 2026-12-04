"""WebSocket hub managing connected Windows node agents and live UI browser subscribers."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

from .b2_storage import b2_client
from .config import TEMP_DIR

if TYPE_CHECKING:
    from .db import InventoryDB
    from .transfers import TransferManager


@dataclass
class AgentConnection:
    hostname: str
    websocket: WebSocket
    connected_at: float = field(default_factory=time.time)
    pending_rpc: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class NodeHub:
    """Routes commands to online nodes and broadcasts live deltas to browser UIs."""

    def __init__(self, db: InventoryDB, transfers: TransferManager) -> None:
        self.db = db
        self.transfers = transfers
        self.agents: dict[str, AgentConnection] = {}
        self.ui_clients: set[WebSocket] = set()
        self._ui_lock = asyncio.Lock()
        self._auto_vault_tasks: dict[str, asyncio.Task[None]] = {}

    def is_online(self, hostname: str) -> bool:
        return hostname in self.agents

    async def register_ui(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._ui_lock:
            self.ui_clients.add(ws)

    async def unregister_ui(self, ws: WebSocket) -> None:
        async with self._ui_lock:
            self.ui_clients.discard(ws)

    async def broadcast_ui(self, event_type: str, data: Any) -> None:
        msg = json.dumps({"type": event_type, "data": data, "ts": time.time()})
        async with self._ui_lock:
            clients = list(self.ui_clients)
        dead: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        if dead:
            async with self._ui_lock:
                for ws in dead:
                    self.ui_clients.discard(ws)

    async def register_agent(
        self,
        hostname: str,
        ws: WebSocket,
        os_info: str,
        ps_version: str,
        local_ip: str,
        drives: list[dict[str, Any]],
        scanning: bool = False,
    ) -> AgentConnection:
        # Close any superseded session for same hostname cleanly
        old = self.agents.get(hostname)
        if old is not None:
            for fut in old.pending_rpc.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("Agent reconnected"))
            try:
                await old.websocket.close()
            except Exception:
                pass

        conn = AgentConnection(hostname=hostname, websocket=ws)
        self.agents[hostname] = conn
        node = await asyncio.to_thread(
            self.db.upsert_node_connect, hostname, os_info, ps_version, local_ip, drives, scanning
        )
        await self.broadcast_ui("node_status", node)
        self.schedule_auto_vault(hostname)
        return conn

    async def unregister_agent(self, hostname: str, conn: AgentConnection, reason: str = "disconnected") -> None:
        current = self.agents.get(hostname)
        if current is not conn:
            return
        self.agents.pop(hostname, None)
        for fut in conn.pending_rpc.values():
            if not fut.done():
                fut.set_exception(RuntimeError(f"Node {hostname} disconnected"))
        self.db.set_node_offline(hostname, reason)
        node = self.db.get_node(hostname)
        if node:
            await self.broadcast_ui("node_status", node)

    async def send_agent_command(self, hostname: str, payload: dict[str, Any]) -> bool:
        conn = self.agents.get(hostname)
        if conn is None:
            return False
        async with conn.send_lock:
            try:
                await conn.websocket.send_text(json.dumps(payload))
                return True
            except Exception:
                return False

    async def request_rpc(
        self, hostname: str, payload: dict[str, Any], timeout: float = 25.0
    ) -> dict[str, Any]:
        conn = self.agents.get(hostname)
        if conn is None:
            raise RuntimeError(f"Node {hostname} is offline")
        req_id = uuid.uuid4().hex[:12]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        conn.pending_rpc[req_id] = fut
        msg = {**payload, "request_id": req_id}
        try:
            async with conn.send_lock:
                await conn.websocket.send_text(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            conn.pending_rpc.pop(req_id, None)

    async def handle_agent_message(self, hostname: str, conn: AgentConnection, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except Exception:
            return
        mtype = msg.get("type", "")

        # Resolve RPC futures first
        req_id = msg.get("request_id")
        if req_id and req_id in conn.pending_rpc:
            fut = conn.pending_rpc.get(req_id)
            if fut and not fut.done():
                fut.set_result(msg)
            return

        if mtype == "heartbeat":
            await asyncio.to_thread(
                self.db.update_heartbeat,
                hostname,
                msg.get("drives"),
                msg.get("scan_progress"),
                None,
            )
            node = await asyncio.to_thread(self.db.get_node, hostname)
            if node:
                await self.broadcast_ui("node_status", node)

        elif mtype == "pull_file_error":
            tid = msg.get("transfer_id", "")
            t = self.transfers.get_pull(tid)
            if t:
                t.error = str(msg.get("error") or "Failed to read file on node")
                t.ready_event.set()
                try:
                    t.queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass

        elif mtype == "scan_progress":
            prog = msg.get("scan_progress") or {}
            is_running = bool(prog.get("running", True))
            await asyncio.to_thread(
                self.db.update_heartbeat,
                hostname,
                msg.get("drives"),
                prog,
                True if is_running else None,
            )
            await self.broadcast_ui(
                "scan_progress",
                {
                    "hostname": hostname,
                    "drives": msg.get("drives"),
                    "scan_progress": prog,
                },
            )

    def schedule_auto_vault(self, hostname: str) -> None:
        task = self._auto_vault_tasks.get(hostname)
        if task and not task.done():
            return
        self._auto_vault_tasks[hostname] = asyncio.create_task(self._run_auto_vault(hostname))

    async def _run_auto_vault(self, hostname: str) -> None:
        await asyncio.sleep(0.5)
        while self.is_online(hostname):
            pending = self.db.list_pending_auto_vault(hostname)
            if not pending:
                break
            for item in pending:
                if not self.is_online(hostname):
                    break
                try:
                    await self.transfers.sync_item_to_vault(self, hostname, item["path"])
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            # Re-check in case user staged more items while syncing
            await asyncio.sleep(0.5)
            if not self.db.list_pending_auto_vault(hostname):
                break

    async def watchdog_loop(self, timeout_sec: int = 18) -> None:
        while True:
            await asyncio.sleep(5)
            try:
                stale = self.db.mark_stale_nodes_offline(timeout_sec)
                for h in stale:
                    conn = self.agents.pop(h, None)
                    if conn:
                        try:
                            await conn.websocket.close()
                        except Exception:
                            pass
                    node = self.db.get_node(h)
                    if node:
                        await self.broadcast_ui("node_status", node)
                self.transfers.prune_old_temp_files()
            except Exception:
                pass

    async def sync_db_to_b2_once(self) -> None:
        if not b2_client.is_configured():
            return
        if not await asyncio.to_thread(self.db.has_unsynced_changes):
            return
        snap_path = TEMP_DIR / "b2_sync_snap.db"
        try:
            changes = await asyncio.to_thread(self.db.create_snapshot, snap_path)
            await asyncio.to_thread(b2_client.backup_state, snap_path)
            await asyncio.to_thread(self.db.mark_b2_synced, changes)
        except Exception:
            snap_path.unlink(missing_ok=True)

    async def b2_state_sync_loop(self, interval_sec: int = 45) -> None:
        while True:
            await asyncio.sleep(interval_sec)
            await self.sync_db_to_b2_once()
