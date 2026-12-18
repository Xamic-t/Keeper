"""Day 2 商业化吞吐优化定向单测：
1. batch_confirm 单事务批量落库 + 去重触发刷新 + 后台 20 条/批向量化（200 条 < 0.5s）
2. core/http.py 连接池复用、lifespan 关闭与 429/5xx 抖动退避重试
3. db.py 连接池配置升级与后台并发 Semaphore(4) 护栏
"""

import asyncio
import time

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.config import settings
from app.core import http as http_core
from app.db import get_bg_semaphore
from app.models.fact import Fact, Tag
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import confirm as confirm_service
from app.services import embedding as embedding_service
from app.services import preference_inference as pref_service
from app.services import profile as profile_service
from app.services import rag as rag_service
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def test_batch_confirm_200_facts_fast_and_batched_embedding(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """200 条跨 2 人批量确认：< 0.5s 返回、按去重人刷新、后台每批 20 条向量化。"""
    async with rls_session(single_user.id) as session:
        p1 = (
            await create_person(session, single_user.id, nickname="陈姐", roles=["customer"])
        ).person
        p2 = (
            await create_person(session, single_user.id, nickname="赵总", roles=["customer"])
        ).person
        assert p1.id is not None and p2.id is not None

        fact_ids: list[int] = []
        for idx in range(200):
            pid = p1.id if idx % 2 == 0 else p2.id
            category = "preference" if idx % 3 == 0 else "structure"
            fact = Fact(
                user_id=single_user.id,
                person_id=pid,
                content=f"喜欢第{idx}号白茶样本",
                category=category,
                confidence=0.9,
                source_type="manual",
                evidence="原文",
                status="pending",
            )
            session.add(fact)
            await session.flush()
            assert fact.id is not None
            fact_ids.append(fact.id)
        await session.commit()

    summary_calls: list[int] = []
    pref_calls: list[int] = []
    embed_batch_sizes: list[int] = []
    bg_tasks: list[asyncio.Task[None]] = []

    async def _fake_summary(_uid: int, pid: int):
        summary_calls.append(pid)
        return None

    async def _fake_pref(_uid: int, pid: int):
        pref_calls.append(pid)
        return None

    orig_schedule = rag_service.schedule_index_facts_batch

    async def _capture_schedule(uid: int, fids):
        task = await orig_schedule(uid, fids)
        if task is not None:
            bg_tasks.append(task)
        return task

    async def _fake_post_with_retry(url: str, *, headers=None, json=None, **kwargs):
        batch = list((json or {}).get("input") or [])
        embed_batch_sizes.append(len(batch))

        class _Resp:
            status_code = 200

            def raise_for_status(self) -> None:
                return None

            def json(self):
                return {
                    "data": [
                        {"index": i, "embedding": [0.01] * settings.embedding_dim}
                        for i in range(len(batch))
                    ]
                }

        return _Resp()

    monkeypatch.setattr(profile_service, "schedule_summary_refresh", _fake_summary)
    monkeypatch.setattr(pref_service, "schedule_preference_refresh", _fake_pref)
    monkeypatch.setattr(rag_service, "schedule_index_facts_batch", _capture_schedule)
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("sk-test"))
    monkeypatch.setattr(embedding_service, "post_with_retry", _fake_post_with_retry)

    started = time.perf_counter()
    async with rls_session(single_user.id) as session:
        result = await confirm_service.batch_confirm(session, fact_ids, single_user.id)
    elapsed = time.perf_counter() - started

    assert result.confirmed == 200
    assert result.skipped == 0
    assert elapsed < 0.5, f"200 条批量确认耗时 {elapsed:.3f}s，超出 0.5s 目标"
    # 按去重 person_id 触发，仅 2 次而非 200 次
    assert sorted(summary_calls) == sorted([p1.id, p2.id])
    assert sorted(pref_calls) == sorted([p1.id, p2.id])

    # 等后台批量向量化任务落库，验证每批 20 条共 10 次外呼
    assert len(bg_tasks) == 1
    await bg_tasks[0]
    assert embed_batch_sizes == [20] * 10

    async with rls_session(single_user.id) as session:
        chunk_count = (
            await session.execute(
                select(func.count())
                .select_from(VectorChunk)
                .where(VectorChunk.source_type == "fact", VectorChunk.source_id.in_(fact_ids))
            )
        ).scalar_one()
        tag_count = (
            await session.execute(select(func.count()).select_from(Tag))
        ).scalar_one()
        stale_flags = (
            (
                await session.execute(
                    select(Person.summary_stale).where(Person.id.in_([p1.id, p2.id]))
                )
            )
            .scalars()
            .all()
        )
    assert chunk_count == 200
    assert tag_count >= 200
    assert stale_flags == [True, True]


async def test_batch_confirm_skips_duplicate_and_missing_ids(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重复传入同一 fact_id 或不存在 ID 时，只确认一次并把多余项记入 skipped_ids。"""
    async with rls_session(single_user.id) as session:
        person = (
            await create_person(session, single_user.id, nickname="去重测试", roles=["customer"])
        ).person
        assert person.id is not None
        fact = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="做茶具生意",
            category="structure",
            confidence=0.9,
            source_type="manual",
            evidence="原文",
            status="pending",
        )
        session.add(fact)
        await session.commit()
        assert fact.id is not None
        fid = fact.id

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(rag_service, "schedule_index_facts_batch", _noop)
    monkeypatch.setattr(profile_service, "schedule_summary_refresh", _noop)
    monkeypatch.setattr(pref_service, "schedule_preference_refresh", _noop)

    async with rls_session(single_user.id) as session:
        res = await confirm_service.batch_confirm(session, [fid, fid, 999_999], single_user.id)

    assert res.confirmed == 1
    assert res.skipped == 2
    assert res.skipped_ids == [fid, 999_999]


async def test_http_pool_reuse_close_and_retry_429_5xx(monkeypatch: pytest.MonkeyPatch) -> None:
    """全局 httpx 客户端跨调用复用，关闭后自动重建；遇到 429/503 抖动退避后成功。"""
    await http_core.close_http_client()
    c1 = http_core.get_http_client()
    c2 = http_core.get_http_client()
    assert c1 is c2
    await http_core.close_http_client()
    assert c1.is_closed
    c3 = http_core.get_http_client()
    assert c3 is not c1
    await http_core.close_http_client()

    statuses = [429, 503, 200]
    attempts = 0

    class _RetryingClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, url: str, headers=None, json=None):
            nonlocal attempts
            code = statuses[attempts]
            attempts += 1
            return httpx.Response(code, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "AsyncClient", _RetryingClient)
    resp = await http_core.post_with_retry(
        "https://example.test/v1/embeddings",
        json={"input": ["hi"]},
        max_retries=2,
        base_delay_s=0.01,
    )
    assert resp.status_code == 200
    assert attempts == 3


async def test_db_pool_defaults_and_bg_semaphore_concurrency() -> None:
    """连接池默认升级到 10+10 / recycle=1800 / timeout=15；后台并发护栏限制为 4。"""
    assert settings.db_pool_size == 10
    assert settings.db_max_overflow == 10
    assert settings.db_pool_recycle == 1800
    assert settings.db_pool_timeout == 15
    assert settings.bg_task_concurrency == 4

    sem = get_bg_semaphore()
    active = 0
    peak = 0

    async def _worker() -> None:
        nonlocal active, peak
        async with sem:
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1

    await asyncio.gather(*(_worker() for _ in range(10)))
    assert peak == 4
