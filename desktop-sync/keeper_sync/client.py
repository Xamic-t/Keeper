"""最小权限同步 HTTP 客户端：仅调 `/api/sync/whitelist`、`/api/sync/messages` 与 `/api/sync/ingest-quick`。"""

import logging
from typing import Any

import httpx

from keeper_sync.models import WhitelistEntry, WhitelistSnapshot

logger = logging.getLogger(__name__)


class TokenRevokedError(Exception):
    """401 令牌无效或被远程吊销。"""


class NetworkSyncError(Exception):
    """网络不可达或服务端临时 5xx，应入本地断网续传队列。"""


class SyncApiClient:
    """严格只访问 Keeper 云端 M5 同步网关的轻量客户端。"""

    def __init__(
        self,
        server_url: str,
        device_token: str,
        *,
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.device_token = device_token.strip()
        self.timeout = timeout
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        return {
            "X-Sync-Token": self.device_token,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def fetch_whitelist(self) -> WhitelistSnapshot:
        """拉取最小字段白名单（GET /api/sync/whitelist）。"""
        if not self.device_token:
            raise TokenRevokedError("尚未填写设备配对令牌")
        url = f"{self.server_url}/api/sync/whitelist"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                resp = client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            raise NetworkSyncError(f"连接云端失败: {type(exc).__name__}") from exc

        if resp.status_code == 401:
            raise TokenRevokedError("同步令牌无效或已被手机端远程吊销，请重新配对")
        if resp.status_code >= 500:
            raise NetworkSyncError(f"云端临时不可用 ({resp.status_code})")
        if resp.status_code != 200:
            raise NetworkSyncError(f"白名单请求失败 ({resp.status_code})")

        data = (resp.json() or {}).get("data") or {}
        items = [
            WhitelistEntry(
                person_id=int(it["person_id"]),
                nickname=str(it.get("nickname") or ""),
                aliases=[str(a) for a in (it.get("aliases") or [])],
                platform_ids={str(k): str(v) for k, v in (it.get("platform_ids") or {}).items()},
                circle=str(it.get("circle") or "core"),
            )
            for it in (data.get("items") or [])
        ]
        return WhitelistSnapshot(
            sync_scope=str(data.get("sync_scope") or "core_only"),
            auto_discover_new=bool(data.get("auto_discover_new", False)),
            items=items,
        )

    def push_messages(self, payload: dict[str, Any]) -> dict[str, Any]:
        """推送标准化单聊批次（POST /api/sync/messages）。"""
        if not self.device_token:
            raise TokenRevokedError("尚未填写设备配对令牌")
        url = f"{self.server_url}/api/sync/messages"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                resp = client.post(url, headers=self._headers(), json=payload)
        except httpx.HTTPError as exc:
            raise NetworkSyncError(f"推送失败，已转离线队列: {type(exc).__name__}") from exc

        if resp.status_code == 401:
            raise TokenRevokedError("同步令牌无效或已被手机端远程吊销，请重新配对")
        if resp.status_code >= 500:
            raise NetworkSyncError(f"云端临时不可用 ({resp.status_code})")
        if resp.status_code != 200:
            raise NetworkSyncError(f"推送被拒绝 ({resp.status_code})")

        data = (resp.json() or {}).get("data") or {}
        logger.info(
            "pushed sync batch fp=%s scanned=%s dup=%s denoised=%s pending=%s",
            str(payload.get("fingerprint", ""))[:12],
            data.get("scanned", 0),
            data.get("duplicated", 0),
            data.get("denoised", 0),
            data.get("pending_created", 0),
        )
        return dict(data)

    def ingest_quick(
        self,
        text: str,
        *,
        source: str = "desktop_hotkey",
        self_names: list[str] | None = None,
        person_id: int | None = None,
    ) -> dict[str, Any]:
        """推送多选复制的聊天文本至快速投喂端点（POST /api/sync/ingest-quick）。"""
        if not self.device_token:
            raise TokenRevokedError("尚未填写设备配对令牌")
        if not text or not text.strip():
            raise ValueError("快速投喂文本不能为空")

        payload: dict[str, Any] = {
            "text": text,
            "source": source,
        }
        if self_names:
            cleaned_names = [name.strip() for name in self_names if name and name.strip()]
            if cleaned_names:
                payload["self_names"] = cleaned_names
        if person_id is not None:
            payload["person_id"] = person_id

        url = f"{self.server_url}/api/sync/ingest-quick"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                resp = client.post(url, headers=self._headers(), json=payload)
        except httpx.HTTPError as exc:
            raise NetworkSyncError(f"快速投喂连接失败: {type(exc).__name__}") from exc

        if resp.status_code == 401:
            raise TokenRevokedError("同步令牌无效或已被手机端远程吊销，请重新配对")
        if resp.status_code >= 500:
            raise NetworkSyncError(f"云端临时不可用 ({resp.status_code})")
        if resp.status_code not in (200, 201):
            raise NetworkSyncError(f"快速投喂被拒绝 ({resp.status_code})")

        data = (resp.json() or {}).get("data") or {}
        logger.info(
            "pushed quick ingest source=%s raw_input_id=%s message_count=%s status=%s",
            source,
            data.get("raw_input_id"),
            data.get("message_count", 0),
            data.get("status", ""),
        )
        return dict(data)
