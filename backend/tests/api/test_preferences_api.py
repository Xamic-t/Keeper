"""Phase B 偏好软建议接口契约与双账号 RLS 隔离测试。"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.models.fact import Fact
from app.models.person import Person
from app.services import embedding, rag
from app.services import preference_inference as pref_service
from app.services.vision import ModelReply, vision
from scripts.seed_catalog import seed_catalog_session
from tests.conftest import Account, login, new_client, rls_session


@pytest.fixture(autouse=True)
def _reset_cooldown() -> None:
    pref_service.clear_refresh_cooldowns()


@pytest.fixture
async def catalog_env(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        vec = [0.0] * 1024
        vec[0] = 1.0
        return [list(vec) for _ in texts]

    monkeypatch.setattr(embedding, "embed", fake_embed)

    items = [
        {
            "code": "white_tea_gift",
            "label": "老白茶礼盒",
            "scene_tags": ["品茶"],
            "affinity_clues": "适合喜欢喝白茶和乌龙茶的人群",
            "budget_band": "200-500",
            "avoid_taboos": [],
        }
    ]
    db_url = settings.database_url_migrate or settings.database_url
    assert db_url is not None
    engine = create_async_engine(db_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as admin_session:
            await seed_catalog_session(admin_session, items, force=True)
        yield
    finally:
        async with factory() as admin_session:
            await admin_session.execute(
                text("DELETE FROM catalog_chunks WHERE code = 'white_tea_gift'")
            )
            await admin_session.commit()
        await engine.dispose()


async def test_preferences_api_and_dual_account_rls(
    two_users: tuple[Account, Account],
    catalog_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, user_b = two_users

    async with rls_session(user_a.id) as session:
        person = Person(user_id=user_a.id, nickname="茶友林总")
        session.add(person)
        await session.flush()
        assert person.id is not None
        person_id = person.id

        f1 = Fact(
            user_id=user_a.id,
            person_id=person_id,
            content="平时只喝老白茶",
            category="preference",
            layer="attitude",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f2 = Fact(
            user_id=user_a.id,
            person_id=person_id,
            content="喜欢功夫茶和岩茶",
            category="preference",
            layer="attitude",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f3 = Fact(
            user_id=user_a.id,
            person_id=person_id,
            content="喜欢紫砂茶杯",
            category="preference",
            layer="attitude",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        session.add_all([f1, f2, f3])
        await session.commit()
        for f in (f1, f2, f3):
            await rag.index_fact(session, f)

    async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "suggestions": [
                    {
                        "label": "老白茶礼盒",
                        "reason": "基于已确认喜欢老白茶和功夫茶，适合商务拜访送礼",
                        "cluster_summary": "茶饮偏好",
                        "evidence_fact_ids": [f1.id, f2.id],
                        "catalog_code": "white_tea_gift",
                        "confidence": 0.88,
                    }
                ]
            },
            raw="{}",
            provider="fake",
            model="fake-model",
        )

    monkeypatch.setattr(vision, "extract", fake_extract)

    async with new_client() as client_a, new_client() as client_b:
        csrf_a = await login(client_a, user_a)
        csrf_b = await login(client_b, user_b)

        # A 手动刷新并获取活跃建议
        r_refresh = await client_a.post(
            f"/api/persons/{person_id}/inferred-preferences/refresh",
            headers={"X-CSRF-Token": csrf_a},
        )
        assert r_refresh.status_code == 200
        data_refresh = r_refresh.json()["data"]
        assert len(data_refresh) == 1
        pref_id = data_refresh[0]["id"]
        assert data_refresh[0]["label"] == "老白茶礼盒"
        assert data_refresh[0]["evidence_fact_ids"] == [f1.id, f2.id]

        r_list = await client_a.get(f"/api/persons/{person_id}/inferred-preferences")
        assert r_list.status_code == 200
        assert len(r_list.json()["data"]) == 1

        # B 账号在 RLS 下跨用户全部 404
        assert (
            await client_b.get(f"/api/persons/{person_id}/inferred-preferences")
        ).status_code == 404
        assert (
            await client_b.post(
                f"/api/persons/{person_id}/inferred-preferences/refresh",
                headers={"X-CSRF-Token": csrf_b},
            )
        ).status_code == 404
        assert (
            await client_b.post(
                f"/api/inferred-preferences/{pref_id}/dismiss",
                headers={"X-CSRF-Token": csrf_b},
            )
        ).status_code == 404

        # A 忽略后，活跃列表变空
        r_dismiss = await client_a.post(
            f"/api/inferred-preferences/{pref_id}/dismiss",
            headers={"X-CSRF-Token": csrf_a},
        )
        assert r_dismiss.status_code == 200
        assert r_dismiss.json()["data"]["status"] == "dismissed"

        r_list_after = await client_a.get(f"/api/persons/{person_id}/inferred-preferences")
        assert r_list_after.status_code == 200
        assert r_list_after.json()["data"] == []

    # 校验 keeper_app 确实对 catalog_chunks 无写权限（只读字典表硬防线）
    async with rls_session(user_a.id) as session_ro:
        with pytest.raises(ProgrammingError):
            await session_ro.execute(
                text(
                    "INSERT INTO catalog_chunks (code, label, content) "
                    "VALUES ('hack', 'hack', 'hack')"
                )
            )
            await session_ro.commit()


async def test_preferences_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/persons/1/inferred-preferences")).status_code == 401
