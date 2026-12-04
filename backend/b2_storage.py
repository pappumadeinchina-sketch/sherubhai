"""Backblaze B2 Native API v3 client for cloud file backup and Render state persistence."""

from __future__ import annotations

import base64
import gzip
import hashlib
import http.client
import json
import mimetypes
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, urlparse

from .config import CONFIG_PATH, DB_PATH, TEMP_DIR, ensure_data_dirs, get_b2_env

B2_STATE_DB_KEY = "_orchestrator_state/inventory.db.gz"
B2_STATE_CFG_KEY = "_orchestrator_state/config.json"


class B2Error(RuntimeError):
    """Raised when a Backblaze B2 API operation fails."""


class B2Client:
    """Thread-safe Backblaze B2 Native API v3 storage client."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._auth_token: str = ""
        self._account_id: str = ""
        self._api_url: str = ""
        self._download_url: str = ""
        self._recommended_part_size: int = 100 * 1024 * 1024
        self._bucket_id: str = ""
        self._bucket_name: str = ""
        self._auth_ts: float = 0.0
        self._capabilities: list[str] = []

    def is_configured(self) -> bool:
        env = get_b2_env()
        return bool(env["key_id"] and env["app_key"] and env["bucket_name"])

    def status_summary(self) -> dict[str, Any]:
        env = get_b2_env()
        configured = self.is_configured()
        return {
            "configured": configured,
            "has_key_id": bool(env["key_id"]),
            "has_app_key": bool(env["app_key"]),
            "bucket_name": env["bucket_name"] or self._bucket_name,
            "authorized": bool(self._auth_token and self._bucket_id),
            "api_url": self._api_url,
            "download_url": self._download_url,
        }

    def _json_request(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any] | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req_headers = dict(headers)
        if data is not None:
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, headers=req_headers, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise B2Error(f"B2 HTTP {exc.code}: {body or exc.reason}") from exc
        except Exception as exc:
            raise B2Error(f"B2 request failed: {exc}") from exc

    def authorize(self, force: bool = False) -> None:
        env = get_b2_env()
        if not (env["key_id"] and env["app_key"] and env["bucket_name"]):
            raise B2Error("Backblaze B2 is not configured (set B2_KEY_ID, B2_APPLICATION_KEY, B2_BUCKET_NAME)")

        with self._lock:
            now = time.time()
            if (
                not force
                and self._auth_token
                and self._bucket_id
                and self._bucket_name == env["bucket_name"]
                and (now - self._auth_ts) < 3600 * 12
            ):
                return

            creds = base64.b64encode(f"{env['key_id']}:{env['app_key']}".encode("utf-8")).decode("ascii")
            data = self._json_request(
                "https://api.backblazeb2.com/b2api/v3/b2_authorize_account",
                headers={"Authorization": f"Basic {creds}"},
            )
            storage = data.get("apiInfo", {}).get("storageApi", {})
            self._auth_token = data["authorizationToken"]
            self._account_id = data["accountId"]
            self._api_url = storage["apiUrl"].rstrip("/")
            self._download_url = storage["downloadUrl"].rstrip("/")
            self._recommended_part_size = int(storage.get("recommendedPartSize") or (100 * 1024 * 1024))
            self._capabilities = list(storage.get("capabilities") or [])
            self._bucket_name = env["bucket_name"]
            self._auth_ts = now

            # Resolve bucketId (or auto-create private bucket if Master key / writeBuckets allows)
            restricted_bucket_id = storage.get("bucketId")
            restricted_bucket_name = storage.get("bucketName")
            if restricted_bucket_id and restricted_bucket_name == self._bucket_name:
                self._bucket_id = restricted_bucket_id
                return

            buckets_resp = self._json_request(
                f"{self._api_url}/b2api/v3/b2_list_buckets",
                headers={"Authorization": self._auth_token},
                payload={"accountId": self._account_id, "bucketName": self._bucket_name},
            )
            buckets = buckets_resp.get("buckets") or []
            if buckets:
                self._bucket_id = buckets[0]["bucketId"]
                return

            if "writeBuckets" in self._capabilities:
                created = self._json_request(
                    f"{self._api_url}/b2api/v3/b2_create_bucket",
                    headers={"Authorization": self._auth_token},
                    payload={
                        "accountId": self._account_id,
                        "bucketName": self._bucket_name,
                        "bucketType": "allPrivate",
                    },
                )
                self._bucket_id = created["bucketId"]
                return

            raise B2Error(f"Bucket '{self._bucket_name}' not found and key lacks writeBuckets capability")

    def _with_reauth(self, fn):
        self.authorize(force=False)
        try:
            return fn()
        except B2Error as exc:
            if "401" in str(exc):
                self.authorize(force=True)
                return fn()
            raise

    def upload_file(self, local_path: Path, b2_object_name: str, content_type: str | None = None) -> dict[str, Any]:
        if not local_path.is_file():
            raise B2Error(f"Local file missing: {local_path}")
        size = local_path.stat().st_size
        ctype = content_type or mimetypes.guess_type(local_path.name)[0] or "b2/x-auto"
        clean_name = b2_object_name.lstrip("/")

        if size <= self._recommended_part_size and size <= 95 * 1024 * 1024:
            return self._with_reauth(lambda: self._upload_single(local_path, clean_name, size, ctype))
        return self._with_reauth(lambda: self._upload_large(local_path, clean_name, size, ctype))

    def _upload_single(self, local_path: Path, clean_name: str, size: int, ctype: str) -> dict[str, Any]:
        up_meta = self._json_request(
            f"{self._api_url}/b2api/v3/b2_get_upload_url",
            headers={"Authorization": self._auth_token},
            payload={"bucketId": self._bucket_id},
        )
        upload_url = up_meta["uploadUrl"]
        upload_token = up_meta["authorizationToken"]

        sha1 = hashlib.sha1()
        with local_path.open("rb") as fp:
            while True:
                chunk = fp.read(256 * 1024)
                if not chunk:
                    break
                sha1.update(chunk)
        digest = sha1.hexdigest()

        parsed = urlparse(upload_url)
        conn = http.client.HTTPSConnection(parsed.netloc, timeout=180)
        try:
            path_q = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            conn.putrequest("POST", path_q)
            conn.putheader("Authorization", upload_token)
            conn.putheader("X-Bz-File-Name", quote(clean_name, safe="/"))
            conn.putheader("Content-Type", ctype)
            conn.putheader("Content-Length", str(size))
            conn.putheader("X-Bz-Content-Sha1", digest)
            conn.endheaders()

            with local_path.open("rb") as fp:
                while True:
                    chunk = fp.read(256 * 1024)
                    if not chunk:
                        break
                    conn.send(chunk)

            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            if resp.status >= 400:
                raise B2Error(f"B2 upload HTTP {resp.status}: {raw}")
            return json.loads(raw)
        finally:
            conn.close()

    def _upload_large(self, local_path: Path, clean_name: str, size: int, ctype: str) -> dict[str, Any]:
        part_size = max(10 * 1024 * 1024, min(self._recommended_part_size, 50 * 1024 * 1024))
        start_resp = self._json_request(
            f"{self._api_url}/b2api/v3/b2_start_large_file",
            headers={"Authorization": self._auth_token},
            payload={
                "bucketId": self._bucket_id,
                "fileName": clean_name,
                "contentType": ctype,
            },
        )
        file_id = start_resp["fileId"]
        sha1_list: list[str] = []

        try:
            part_num = 1
            with local_path.open("rb") as fp:
                offset = 0
                while offset < size:
                    chunk_len = min(part_size, size - offset)
                    part_meta = self._json_request(
                        f"{self._api_url}/b2api/v3/b2_get_upload_part_url",
                        headers={"Authorization": self._auth_token},
                        payload={"fileId": file_id},
                    )
                    up_url = part_meta["uploadUrl"]
                    up_tok = part_meta["authorizationToken"]

                    # Compute SHA1 of this part slice
                    fp.seek(offset)
                    h = hashlib.sha1()
                    remaining = chunk_len
                    while remaining > 0:
                        buf = fp.read(min(256 * 1024, remaining))
                        if not buf:
                            break
                        h.update(buf)
                        remaining -= len(buf)
                    part_sha1 = h.hexdigest()

                    parsed = urlparse(up_url)
                    conn = http.client.HTTPSConnection(parsed.netloc, timeout=300)
                    try:
                        path_q = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                        conn.putrequest("POST", path_q)
                        conn.putheader("Authorization", up_tok)
                        conn.putheader("X-Bz-Part-Number", str(part_num))
                        conn.putheader("Content-Length", str(chunk_len))
                        conn.putheader("X-Bz-Content-Sha1", part_sha1)
                        conn.endheaders()

                        fp.seek(offset)
                        remaining = chunk_len
                        while remaining > 0:
                            buf = fp.read(min(256 * 1024, remaining))
                            if not buf:
                                break
                            conn.send(buf)
                            remaining -= len(buf)

                        resp = conn.getresponse()
                        raw = resp.read().decode("utf-8", errors="replace")
                        if resp.status >= 400:
                            raise B2Error(f"B2 upload part {part_num} HTTP {resp.status}: {raw}")
                    finally:
                        conn.close()

                    sha1_list.append(part_sha1)
                    offset += chunk_len
                    part_num += 1

            return self._json_request(
                f"{self._api_url}/b2api/v3/b2_finish_large_file",
                headers={"Authorization": self._auth_token},
                payload={"fileId": file_id, "partSha1Array": sha1_list},
            )
        except Exception:
            try:
                self._json_request(
                    f"{self._api_url}/b2api/v3/b2_cancel_large_file",
                    headers={"Authorization": self._auth_token},
                    payload={"fileId": file_id},
                )
            except Exception:
                pass
            raise

    def download_to_file(self, b2_object_name: str, dest_path: Path) -> int:
        clean_name = b2_object_name.lstrip("/")

        def _do() -> int:
            url = f"{self._download_url}/file/{quote(self._bucket_name)}/{quote(clean_name, safe='/')}"
            req = urllib.request.Request(url, headers={"Authorization": self._auth_token})
            try:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest_path.with_suffix(dest_path.suffix + ".b2part")
                written = 0
                with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as fp:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fp.write(chunk)
                        written += len(chunk)
                tmp.replace(dest_path)
                return written
            except urllib.error.HTTPError as exc:
                raise B2Error(f"B2 download HTTP {exc.code}: {exc.reason}") from exc

        return self._with_reauth(_do)

    def open_download_stream(self, b2_object_name: str) -> tuple[Iterator[bytes], int | None, str]:
        """Return (chunk_iterator, content_length, content_type) streaming from B2."""
        clean_name = b2_object_name.lstrip("/")

        def _open():
            url = f"{self._download_url}/file/{quote(self._bucket_name)}/{quote(clean_name, safe='/')}"
            req = urllib.request.Request(url, headers={"Authorization": self._auth_token})
            try:
                resp = urllib.request.urlopen(req, timeout=120)
                cl = resp.headers.get("Content-Length")
                ct = resp.headers.get("Content-Type") or "application/octet-stream"
                size = int(cl) if (cl and cl.isdigit()) else None

                def _iter() -> Iterator[bytes]:
                    try:
                        while True:
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break
                            yield chunk
                    finally:
                        resp.close()

                return _iter(), size, ct
            except urllib.error.HTTPError as exc:
                raise B2Error(f"B2 download HTTP {exc.code}: {exc.reason}") from exc

        return self._with_reauth(_open)

    def list_files(self, prefix: str = "", max_count: int = 200) -> list[dict[str, Any]]:
        def _do() -> list[dict[str, Any]]:
            resp = self._json_request(
                f"{self._api_url}/b2api/v3/b2_list_file_names",
                headers={"Authorization": self._auth_token},
                payload={
                    "bucketId": self._bucket_id,
                    "prefix": prefix.lstrip("/"),
                    "maxFileCount": max(1, min(max_count, 1000)),
                },
            )
            out: list[dict[str, Any]] = []
            for f in resp.get("files") or []:
                name = f.get("fileName", "")
                if name.startswith("_orchestrator_state/"):
                    continue
                out.append(
                    {
                        "file_id": f.get("fileId", ""),
                        "file_name": name,
                        "size": int(f.get("contentLength") or 0),
                        "content_type": f.get("contentType") or "",
                        "upload_timestamp": int(f.get("uploadTimestamp") or 0) / 1000.0,
                    }
                )
            return out

        return self._with_reauth(_do)

    def delete_file(self, file_name: str, file_id: str) -> None:
        def _do() -> None:
            self._json_request(
                f"{self._api_url}/b2api/v3/b2_delete_file_version",
                headers={"Authorization": self._auth_token},
                payload={"fileName": file_name, "fileId": file_id},
            )

        self._with_reauth(_do)

    # ------------------------------------------------------------------
    # Orchestrator SQLite & Config State Persistence for Render Free Tier
    # ------------------------------------------------------------------

    def restore_state_if_missing(self) -> bool:
        """Restore config.json and inventory.db from B2 on fresh ephemeral container boot."""
        if not self.is_configured():
            return False
        ensure_data_dirs()
        restored = False
        try:
            self.authorize()
        except Exception as exc:
            print(f"[B2 State] Authorization skipped during boot: {exc}")
            return False

        if not CONFIG_PATH.exists():
            try:
                tmp_cfg = TEMP_DIR / "restore_config.json"
                self.download_to_file(B2_STATE_CFG_KEY, tmp_cfg)
                tmp_cfg.replace(CONFIG_PATH)
                restored = True
            except Exception:
                pass

        if not DB_PATH.exists():
            try:
                tmp_gz = TEMP_DIR / "restore_inventory.db.gz"
                self.download_to_file(B2_STATE_DB_KEY, tmp_gz)
                tmp_db = TEMP_DIR / "restore_inventory.db"
                with gzip.open(tmp_gz, "rb") as src, tmp_db.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                tmp_db.replace(DB_PATH)
                tmp_gz.unlink(missing_ok=True)
                restored = True
                print("[B2 State] Restored inventory.db from Backblaze B2.")
            except Exception:
                pass

        return restored

    def backup_state(self, db_snapshot_path: Path | None) -> None:
        if not self.is_configured():
            return
        try:
            if CONFIG_PATH.is_file():
                self.upload_file(CONFIG_PATH, B2_STATE_CFG_KEY, "application/json")
            if db_snapshot_path and db_snapshot_path.is_file():
                gz_path = TEMP_DIR / "inventory_snap.db.gz"
                with db_snapshot_path.open("rb") as src, gzip.open(gz_path, "wb", compresslevel=6) as dst:
                    shutil.copyfileobj(src, dst)
                self.upload_file(gz_path, B2_STATE_DB_KEY, "application/gzip")
                gz_path.unlink(missing_ok=True)
        except Exception as exc:
            print(f"[B2 State] Backup warning: {exc}")
        finally:
            if db_snapshot_path and db_snapshot_path.exists():
                db_snapshot_path.unlink(missing_ok=True)


b2_client = B2Client()
