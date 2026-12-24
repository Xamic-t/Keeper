"""Batch M5 单测：云端同步设备配对、最小权限边界（401）、吊销失效、指纹幂等与双账号 RLS。"""

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.config import settings
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.person import Person
from app.models.relationship import Relationship
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


async def test_sync_device_pairing_minimal_privilege_revoke_and_rls(
    two_users: tuple[Account, Account], monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRD §6.2/6.5：配对令牌最小权限（打业务接口全 401）、远程吊销即失效、双账号 RLS 隔离。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    user_a, user_b = two_users

    async with rls_session(user_a.id) as session:
        p_core = Person(
            user_id=user_a.id,
            nickname="王姐",
            aliases=["王总"],
            platform_ids={"wechat": "wxid_wangjie"},
            status="confirmed",
        )
        p_pool = Person(
            user_id=user_a.id,
            nickname="泛客小张",
            platform_ids={"wechat": "wxid_xiaozhang"},
            status="confirmed",
        )
        session.add_all([p_core, p_pool])
        await session.flush()
        assert p_core.id is not None and p_pool.id is not None
        session.add_all(
            [
                Relationship(user_id=user_a.id, person_id=p_core.id, circle="core"),
                Relationship(user_id=user_a.id, person_id=p_pool.id, circle="pool"),
                Fact(
                    user_id=user_a.id,
                    person_id=p_core.id,
                    content="绝对机密事实不应出现在白名单",
                    category="permanent",
                    layer="meta",
                    confidence=1.0,
                    source_type="manual",
                    status="confirmed",
                ),
            ]
        )
        await session.commit()

    async with new_client() as ca, new_client() as cb, new_client() as c_sync:
        csrf_a = await login(ca, user_a)
        csrf_b = await login(cb, user_b)

        # 1. 创建配对设备（明文令牌仅本次返回一次）
        created = await ca.post(
            "/api/sync/devices",
            json={"name": "店里 Windows", "sync_scope": "core_only"},
            headers=csrf_headers(csrf_a),
        )
        assert created.status_code == 201
        dev_data = created.json()["data"]
        dev_id = dev_data["id"]
        token = dev_data["token"]
        assert token.startswith(f"ks_{user_a.id}_")
        assert dev_data["token_prefix"] == token[:16]

        # 列表接口绝不回显明文 token
        list_a = await ca.get("/api/sync/devices")
        assert list_a.status_code == 200
        assert len(list_a.json()["data"]) == 1
        assert "token" not in list_a.json()["data"][0]

        # 账号 B 看不到账号 A 的设备，越权吊销返回 404
        assert (await cb.get("/api/sync/devices")).json()["data"] == []
        assert (
            await cb.delete(f"/api/sync/devices/{dev_id}", headers=csrf_headers(csrf_b))
        ).status_code == 404

        # 2. 最小权限硬检验：拿 X-Sync-Token 访问业务接口一律 401！
        sync_headers = {"X-Sync-Token": token}
        forbidden_paths = ("/api/persons", "/api/ledger", "/api/confirmations", "/api/products")
        for forbidden_path in forbidden_paths:
            resp = await c_sync.get(forbidden_path, headers=sync_headers)
            assert resp.status_code == 401, f"{forbidden_path} should reject X-Sync-Token with 401"

        # 3. GET /api/sync/whitelist：core_only 只返回核心圈且仅含最小字段（零事实/往来）
        wl = await c_sync.get("/api/sync/whitelist", headers=sync_headers)
        assert wl.status_code == 200
        wl_data = wl.json()["data"]
        assert wl_data["sync_scope"] == "core_only"
        assert len(wl_data["items"]) == 1
        item = wl_data["items"][0]
        assert set(item.keys()) == {"person_id", "nickname", "aliases", "platform_ids", "circle"}
        assert item["nickname"] == "王姐" and item["circle"] == "core"
        assert "绝对机密" not in wl.text

        # 4. 伪造篡改 user_id 的令牌一律 401
        forged = token.replace(f"ks_{user_a.id}_", f"ks_{user_b.id}_", 1)
        assert (
            await c_sync.get("/api/sync/whitelist", headers={"X-Sync-Token": forged})
        ).status_code == 401

        # 5. 远程吊销后立即 401
        rev = await ca.delete(f"/api/sync/devices/{dev_id}", headers=csrf_headers(csrf_a))
        assert rev.status_code == 200 and rev.json()["data"]["revoked_at"] is not None
        assert (await c_sync.get("/api/sync/whitelist", headers=sync_headers)).status_code == 401


async def test_sync_messages_fingerprint_idempotency_scope_and_denoise(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同指纹连推 2 次仅 1 份；core_only 跳过泛客；纯水话降噪；高价值抽取落 pending。"""
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))

    async with rls_session(single_user.id) as session:
        p_core = Person(
            user_id=single_user.id,
            nickname="陈姐",
            platform_ids={"wechat": "wxid_chenjie"},
            status="confirmed",
        )
        p_pool = Person(
            user_id=single_user.id,
            nickname="路人甲",
            platform_ids={"wechat": "wxid_pool"},
            status="confirmed",
        )
        session.add_all([p_core, p_pool])
        await session.flush()
        assert p_core.id is not None and p_pool.id is not None
        session.add_all(
            [
                Relationship(user_id=single_user.id, person_id=p_core.id, circle="core"),
                Relationship(user_id=single_user.id, person_id=p_pool.id, circle="pool"),
            ]
        )
        await session.commit()
        core_id = p_core.id

    extract_calls = 0

    async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
        nonlocal extract_calls
        extract_calls += 1
        return ModelReply(
            parsed={
                "is_chat": True,
                "person_id": core_id,
                "segments": [
                    {
                        "speaker": "陈姐",
                        "content": "下周五公司 30 人下午茶预算 3000，总监坚果过敏",
                        "said_at": "2026-12-13T10:30:00+08:00",
                    }
                ],
                "facts": [
                    {
                        "content": "公司总监坚果过敏",
                        "category": "taboo",
                        "layer": "meta",
                        "confidence": 0.95,
                        "evidence": "总监坚果过敏",
                    }
                ],
                "events": [],
                "ledgers": [],
            },
            raw="{}",
            provider="fake",
            model="fake",
        )

    monkeypatch.setattr(vision, "extract", fake_extract)

    async with new_client() as ca, new_client() as c_sync:
        csrf_a = await login(ca, single_user)
        dev = (
            await ca.post(
                "/api/sync/devices",
                json={"name": "MacBook", "sync_scope": "core_only"},
                headers=csrf_headers(csrf_a),
            )
        ).json()["data"]
        headers = {"X-Sync-Token": dev["token"]}

        # 1. core_only 跳过泛客池联系人
        r_pool = await c_sync.post(
            "/api/sync/messages",
            json={
                "platform": "wechat",
                "external_id": "wxid_pool",
                "display_name": "路人甲",
                "fingerprint": "fp-pool-001",
                "messages": [{"speaker": "路人甲", "content": "明天定 10 盒礼盒"}],
            },
            headers=headers,
        )
        assert r_pool.status_code == 200 and r_pool.json()["data"]["skipped"] == 1
        assert extract_calls == 0

        # 2. 纯水话走 M2 一级降噪，不调模型，pending_created == 0
        r_noise = await c_sync.post(
            "/api/sync/messages",
            json={
                "platform": "wechat",
                "external_id": "wxid_chenjie",
                "display_name": "陈姐",
                "fingerprint": "fp-noise-001",
                "messages": [{"speaker": "陈姐", "content": "收到，谢谢，已转"}],
            },
            headers=headers,
        )
        assert r_noise.status_code == 200
        d_noise = r_noise.json()["data"]
        assert d_noise["denoised"] == 1 and d_noise["pending_created"] == 0
        assert extract_calls == 0

        # 3. 高价值批次连推 2 次：第 1 次抽取落 pending，第 2 次严格指纹幂等 duplicated=1
        payload_val = {
            "platform": "wechat",
            "external_id": "wxid_chenjie",
            "display_name": "陈姐",
            "fingerprint": "fp-val-001",
            "messages": [
                {
                    "speaker": "陈姐",
                    "content": "下周五公司 30 人下午茶预算 3000，总监坚果过敏",
                    "said_at": "2026-12-13T10:30:00+08:00",
                }
            ],
        }
        r1 = await c_sync.post("/api/sync/messages", json=payload_val, headers=headers)
        r2 = await c_sync.post("/api/sync/messages", json=payload_val, headers=headers)
        assert r1.status_code == 200 and r1.json()["data"]["pending_created"] == 1
        assert r2.status_code == 200 and r2.json()["data"]["duplicated"] == 1
        assert extract_calls == 1

    async with rls_session(single_user.id) as session:
        raw_cnt = (
            await session.execute(
                select(func.count(RawInput.id)).where(RawInput.sync_fingerprint == "fp-val-001")
            )
        ).scalar_one()
        assert raw_cnt == 1
        rel = (
            await session.execute(select(Relationship).where(Relationship.person_id == core_id))
        ).scalar_one()
        assert rel.last_interaction_at is not None
        facts = (
            await session.execute(select(Fact).where(Fact.person_id == core_id))
        ).scalars().all()
        assert len(facts) == 1
        assert facts[0].status == "confirmed"
        assert facts[0].captured_by == "ai_auto"
