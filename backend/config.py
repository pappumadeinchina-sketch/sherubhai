"""Configuration, persistent pairing token, skip rules, and LAN IP detection."""

from __future__ import annotations

import json
import os
import secrets
import socket
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
VAULT_DIR = DATA_DIR / "vault"
TEMP_DIR = DATA_DIR / "temp"
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "inventory.db"

ALLOWED_EXTENSIONS: list[str] = [
    ".pdf",
    ".doc",
    ".docx",
    ".xlsx",
    ".jpg",
    ".jpeg",
    ".png",
    ".mp4",
]

# Explicit Windows system paths & reasons shown in Help/Config and enforced by agent.
SKIP_WINDOWS_PATHS: list[dict[str, str]] = [
    {"path": r"C:\Windows\Temp", "reason": "Temporary files"},
    {"path": r"C:\Windows\SoftwareDistribution", "reason": "Windows Update cache"},
    {"path": r"C:\Windows\WinSxS", "reason": "Windows component store"},
    {"path": r"C:\Windows\Logs", "reason": "System logs"},
    {"path": r"C:\$Recycle.Bin", "reason": "Recycle Bin"},
    {"path": r"C:\System Volume Information", "reason": "Protected system data"},
    {"path": r"C:\ProgramData\Microsoft\Windows\WER", "reason": "Error reports"},
    {"path": r"C:\Program Files\WindowsApps", "reason": "Managed application packages"},
]

SKIP_DIR_NAMES: list[str] = [
    # Build & dev folders
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".git",
    ".svn",
    ".hg",
    ".next",
    ".nuxt",
    ".turbo",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".gradle",
    ".nuget",
    "obj",
    "target",
    # Browser & application caches
    "Cache",
    "Cache_Data",
    "Code Cache",
    "GPUCache",
    "DawnCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "ShaderCache",
    "GrShaderCache",
    "Service Worker",
    "IndexedDB",
    "Local Storage",
    "Session Storage",
    "blob_storage",
    "WebStorage",
    "Crashpad",
    "CrashReports",
    "Temporary Internet Files",
    "INetCache",
    "CryptnetUrlCache",
    "cache2",
    "startupCache",
    "thumbnails",
    ".thumbnails",
    "CacheStorage",
    "SquirrelTemp",
    "D3DSCache",
    "Package Cache",
    "npm-cache",
    "_cacache",
    ".cache",
    "EBWebView",
    "WebView",
    "WebView2",
    "CrashDumps",
    ".gradle",
    ".dotnet",
    ".vscode",
    ".vscode-shared",
    ".android",
    ".arduinoIDE",
    ".ollama",
    ".copilot",
    ".cline",
    ".codex",
    ".EasyOCR",
    ".matplotlib",
    ".redhat",
    ".skiko",
    ".e4mc_cache",
    ".npm",
    ".yarn",
    ".pnpm-store",
    ".cargo",
    ".rustup",
    ".m2",
]

SKIP_FILE_PATTERNS: list[str] = [
    "*.tmp",
    "*.temp",
    "*.log",
    "Thumbs.db",
    "desktop.ini",
    "~$*",
]


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict[str, Any]:
    ensure_data_dirs()
    env_token = os.environ.get("ORCH_AUTH_TOKEN", "").strip()
    defaults: dict[str, Any] = {
        "auth_token": env_token or secrets.token_urlsafe(18),
        "port": int(os.environ.get("PORT", "8000") or "8000"),
        "skip_entire_windows_dir": True,
        "skip_app_and_program_dirs": True,
        "heartbeat_timeout_sec": 18,
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update(saved)
                if env_token:
                    defaults["auth_token"] = env_token
                elif not defaults.get("auth_token"):
                    defaults["auth_token"] = secrets.token_urlsafe(18)
                return defaults
        except Exception:
            pass
    save_config(defaults)
    return defaults


def get_b2_env() -> dict[str, str]:
    """Read Backblaze B2 credentials strictly from environment variables."""
    return {
        "key_id": os.environ.get("B2_KEY_ID", "").strip(),
        "app_key": os.environ.get("B2_APPLICATION_KEY", "").strip(),
        "bucket_name": os.environ.get("B2_BUCKET_NAME", "").strip(),
    }


def save_config(cfg: dict[str, Any]) -> None:
    ensure_data_dirs()
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def rotate_token() -> str:
    cfg = load_config()
    cfg["auth_token"] = secrets.token_urlsafe(18)
    save_config(cfg)
    return cfg["auth_token"]


def detect_lan_ips() -> list[str]:
    """Return distinct non-loopback IPv4 addresses on this machine for LAN node pairing."""
    ips: list[str] = []
    seen: set[str] = set()

    # Primary outbound interface IP via UDP route lookup (no packets sent).
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127.") and ip not in seen:
                seen.add(ip)
                ips.append(ip)
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in seen:
                seen.add(ip)
                ips.append(ip)
    except Exception:
        pass

    return ips
