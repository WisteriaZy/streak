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
    backup_keep_days: int = 14
    sse_heartbeat_seconds: float = 25.0
    server_device_id: str = "server"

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
        backup_keep_days = max(1, int(os.getenv("BACKUP_KEEP_DAYS", "14")))
        sse_heartbeat = float(os.getenv("SSE_HEARTBEAT_SECONDS", "25"))
        server_device_id = os.getenv("SERVER_DEVICE_ID", "server").strip() or "server"
        return cls(
            data_dir=data_dir,
            sync_token=sync_token,
            mcp_token=mcp_token,
            port=port,
            backup_keep_days=backup_keep_days,
            sse_heartbeat_seconds=sse_heartbeat,
            server_device_id=server_device_id,
        )
