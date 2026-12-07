from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    sync_token: str
    mcp_token: str
    port: int = 8016
    mcp_port: int = 8017
    sync_host: str = "0.0.0.0"
    mcp_host: str = "0.0.0.0"
    backup_keep_days: int = 14
    sse_heartbeat_seconds: float = 25.0
    server_device_id: str = "server"
    hub_base_url: str = ""
    hub_api_key: str = ""
    digest_enabled: bool = True
    digest_hour: int = 6
    digest_timeout_seconds: float = 30.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "streak.db"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.getenv("DATA_DIR", "./data")).resolve()
        sync_token = os.getenv("SYNC_TOKEN", "").strip()
        mcp_token = os.getenv("MCP_TOKEN", "").strip()
        port = int(os.getenv("PORT", "8016"))
        mcp_port = int(os.getenv("MCP_PORT", "8017"))
        sync_host = os.getenv("SYNC_HOST", "0.0.0.0").strip() or "0.0.0.0"
        mcp_host = os.getenv("MCP_HOST", "0.0.0.0").strip() or "0.0.0.0"
        backup_keep_days = max(1, int(os.getenv("BACKUP_KEEP_DAYS", "14")))
        sse_heartbeat = float(os.getenv("SSE_HEARTBEAT_SECONDS", "25"))
        server_device_id = os.getenv("SERVER_DEVICE_ID", "server").strip() or "server"
        hub_base_url = os.getenv("HUB_BASE_URL", "").strip().rstrip("/")
        hub_api_key = os.getenv("HUB_API_KEY", "").strip()
        digest_enabled = os.getenv("DIGEST_ENABLED", "1").strip().lower() not in {
            "0",
            "false",
            "no",
            "off",
        }
        digest_hour = max(0, min(23, int(os.getenv("DIGEST_HOUR", "6"))))
        digest_timeout = float(os.getenv("DIGEST_TIMEOUT_SECONDS", "30"))
        return cls(
            data_dir=data_dir,
            sync_token=sync_token,
            mcp_token=mcp_token,
            port=port,
            mcp_port=mcp_port,
            sync_host=sync_host,
            mcp_host=mcp_host,
            backup_keep_days=backup_keep_days,
            sse_heartbeat_seconds=sse_heartbeat,
            server_device_id=server_device_id,
            hub_base_url=hub_base_url,
            hub_api_key=hub_api_key,
            digest_enabled=digest_enabled,
            digest_hour=digest_hour,
            digest_timeout_seconds=digest_timeout,
        )
