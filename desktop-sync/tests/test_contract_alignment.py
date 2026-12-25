"""Sprint 3 契约对齐单测：验证 desktop-sync 客户端与云端 `/api/sync/*` 网关协议一致且严守最小权限边界。"""

import json
from typing import Any

import httpx
import pytest

from keeper_sync.client import NetworkSyncError, SyncApiClient, TokenRevokedError


def test_sync_client_only_calls_minimal_sync_endpoints_and_parses_contract() -> None:
    seen_paths: list[str] = []
    seen_headers: list[dict[str, str]] = []
    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        seen_headers.append(dict(request.headers))
        if request.url.path == "/api/sync/whitelist":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "sync_scope": "core_only",
                        "auto_discover_new": False,
                        "items": [
                            {
                                "person_id": 7,
                                "nickname": "王姐",
                                "aliases": ["王总"],
                                "platform_ids": {"wechat": "wxid_7"},
                                "circle": "core",
                            }
                        ],
                    }
                },
            )
        if request.url.path == "/api/sync/messages":
            seen_bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "data": {
                        "scanned": 1,
                        "duplicated": 0,
                        "denoised": 0,
                        "pending_created": 1,
                        "skipped": 0,
                        "raw_input_id": 99,
                    }
                },
            )
        return httpx.Response(404)

    client = SyncApiClient(
        "http://127.0.0.1:8000",
        "ksync_1_deadbeef",
        transport=httpx.MockTransport(handler),
    )
    snap = client.fetch_whitelist()
    assert snap.sync_scope == "core_only"
    assert snap.auto_discover_new is False
    assert len(snap.items) == 1
    assert snap.items[0].person_id == 7

    res = client.push_messages(
        {
            "platform": "wechat",
            "external_id": "wxid_7",
            "display_name": "王姐",
            "fingerprint": "a" * 48,
            "messages": [{"speaker": "other", "content": "下周团建订 30 份茶歇", "said_at": None}],
        }
    )
    assert res["raw_input_id"] == 99
    assert seen_paths == ["/api/sync/whitelist", "/api/sync/messages"]
    assert all(h.get("x-sync-token") == "ksync_1_deadbeef" for h in seen_headers)
    assert seen_bodies[0]["platform"] == "wechat"


def test_sync_client_maps_401_to_revoked_and_503_to_network_error() -> None:
    revoked_client = SyncApiClient(
        "http://127.0.0.1:8000",
        "ksync_1_revoked",
        transport=httpx.MockTransport(lambda _req: httpx.Response(401)),
    )
    with pytest.raises(TokenRevokedError):
        revoked_client.fetch_whitelist()

    down_client = SyncApiClient(
        "http://127.0.0.1:8000",
        "ksync_1_ok",
        transport=httpx.MockTransport(lambda _req: httpx.Response(503)),
    )
    with pytest.raises(NetworkSyncError):
        down_client.push_messages(
            {
                "platform": "wechat",
                "fingerprint": "b" * 48,
                "messages": [{"speaker": "other", "content": "hi"}],
            }
        )


def test_sync_client_ingest_quick_contract_and_error_mapping() -> None:
    seen_paths: list[str] = []
    seen_headers: list[dict[str, str]] = []
    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        seen_headers.append(dict(request.headers))
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "data": {
                    "raw_input_id": 108,
                    "raw_input_ids": [108],
                    "status": "accepted",
                    "message_count": 2,
                },
                "meta": {},
            },
        )

    client = SyncApiClient(
        "http://127.0.0.1:8000",
        "ksync_1_quicktok",
        transport=httpx.MockTransport(handler),
    )
    res = client.ingest_quick(
        "王姐 2026-12-25 14:20:00\n下周团建要30份\n小张 2026-12-25 14:21:00\n收到",
        source="desktop_hotkey",
        self_names=["小张", "  "],
    )
    assert res["raw_input_id"] == 108
    assert res["message_count"] == 2
    assert seen_paths == ["/api/sync/ingest-quick"]
    assert seen_headers[0].get("x-sync-token") == "ksync_1_quicktok"
    assert seen_bodies[0]["source"] == "desktop_hotkey"
    assert seen_bodies[0]["self_names"] == ["小张"]

    with pytest.raises(ValueError):
        client.ingest_quick("   ")

    revoked = SyncApiClient(
        "http://127.0.0.1:8000",
        "ksync_1_revoked",
        transport=httpx.MockTransport(lambda _req: httpx.Response(401)),
    )
    with pytest.raises(TokenRevokedError):
        revoked.ingest_quick("hello")

    unavailable = SyncApiClient(
        "http://127.0.0.1:8000",
        "ksync_1_ok",
        transport=httpx.MockTransport(lambda _req: httpx.Response(503)),
    )
    with pytest.raises(NetworkSyncError):
        unavailable.ingest_quick("hello")
