"""v1.3.0 持久化后台任务队列（SKIP LOCKED）与 Owner 系统健康治理单测（含双账号 RLS 与权限校验）。"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.main import app
from app.models.audit import AdminAuditLog
from app.models.job import BackgroundJob
from app.services import ingest as ingest_service
from app.services import job_queue
from tests.conftest import Account, create_user, delete_users, rls_session


async def test_job_queue_dedup_stale_recovery_retry_and_rls(
    two_users: tuple[Account, Account],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, user_b = two_users

    # 1) 幂等入队：同活跃 dedup_key 返回同一任务 ID，不重复插行
    async with rls_session(user_a.id) as session_a:
        jid1 = await job_queue.enqueue(
            session_a,
            user_id=user_a.id,
            kind="extract",
            payload={"raw_input_id": 999},
            dedup_key="extract:999",
            max_attempts=2,
        )
        jid2 = await job_queue.enqueue(
            session_a,
            user_id=user_a.id,
            kind="extract",
            payload={"raw_input_id": 999},
            dedup_key="extract:999",
            max_attempts=2,
        )
        assert jid1 is not None and jid1 == jid2

    # 2) 双账号 RLS 隔离：user_b 看不到也领不到 user_a 的任务
    async with rls_session(user_b.id) as session_b:
        claimed_b = await job_queue.claim_next_for_user(session_b)
        assert claimed_b is None

    # 3) 模拟任务失败：第 1 次退避回 pending，第 2 次达到 max_attempts 落 failed
    async def always_fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(ingest_service, "run_extraction", always_fail)
    processed1 = await job_queue.drain_user_queue(user_a.id, max_jobs=5)
    assert processed1 == 1

    async with rls_session(user_a.id) as session_a:
        job = await session_a.get(BackgroundJob, jid1)
        assert job is not None
        assert job.status == "pending"
        assert job.attempts == 1
        assert job.last_error == "RuntimeError"
        # 人工把 run_after 拨回过去触发第 2 次重试
        job.run_after = datetime.now(UTC) - timedelta(seconds=5)
        session_a.add(job)
        await session_a.commit()

    processed2 = await job_queue.drain_user_queue(user_a.id, max_jobs=5)
    assert processed2 == 1

    async with rls_session(user_a.id) as session_a:
        job = await session_a.get(BackgroundJob, jid1)
        assert job is not None
        assert job.status == "failed"
        assert job.attempts == 2

    # 4) 崩溃卡死任务（running 且 locked_at > 5 分钟）自动回收
    async with rls_session(user_a.id) as session_a:
        stale = BackgroundJob(
            user_id=user_a.id,
            kind="extract",
            payload={"raw_input_id": 888},
            status="running",
            attempts=1,
            max_attempts=3,
            locked_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        session_a.add(stale)
        await session_a.commit()
        await session_a.refresh(stale)

        recovered = await job_queue.claim_next_for_user(session_a)
        assert recovered is not None
        assert recovered.id == stale.id
        assert recovered.attempts == 2


async def test_admin_system_health_and_retry_failed_jobs_permissions(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = create_user("owner-health", role="owner")
    try:
        # 给普通成员造一条失败任务
        async with rls_session(single_user.id) as session_u:
            failed_job = BackgroundJob(
                user_id=single_user.id,
                kind="extract",
                payload={"raw_input_id": 777},
                status="failed",
                attempts=3,
                max_attempts=3,
                last_error="TimeoutError",
            )
            session_u.add(failed_job)
            await session_u.commit()
            await session_u.refresh(failed_job)

        transport = httpx.ASGITransport(app=app)

        # 普通成员访问管理接口一律 403
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as cm:
            await cm.post(
                "/api/auth/login",
                json={"username": single_user.username, "password": single_user.password},
            )
            csrf_m = cm.cookies.get("csrf", "")
            r_health_m = await cm.get("/api/admin/system-health")
            r_retry_m = await cm.post(
                "/api/admin/jobs/retry-failed", headers={"X-CSRF-Token": csrf_m}
            )
            assert r_health_m.status_code == 403
            assert r_retry_m.status_code == 403

        # 防止 worker tick 真的去跑不存在的 raw_input_id
        async def noop_extract(*_args: object, **_kwargs: object) -> None:
            return None

        monkeypatch.setattr(ingest_service, "run_extraction", noop_extract)

        # Owner 查看健康聚合 & 一键重试失败任务
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as co:
            login_o = await co.post(
                "/api/auth/login",
                json={"username": owner.username, "password": owner.password},
            )
            assert login_o.status_code == 200
            csrf_o = co.cookies.get("csrf", "")

            r_health = await co.get("/api/admin/system-health")
            assert r_health.status_code == 200
            data = r_health.json()["data"]
            assert data["jobs"]["failed"] >= 1
            assert "coverage_pct" in data["rag"]

            r_retry = await co.post(
                "/api/admin/jobs/retry-failed", headers={"X-CSRF-Token": csrf_o}
            )
            assert r_retry.status_code == 200
            assert r_retry.json()["data"]["requeued"] >= 1

        # 确认失败任务已被重试并消费为 done，且审计日志有记录
        async with rls_session(single_user.id) as session_u:
            refreshed = await session_u.get(BackgroundJob, failed_job.id)
            assert refreshed is not None
            assert refreshed.status == "done"

        async with rls_session(owner.id) as session_o:
            logs = (
                await session_o.execute(
                    select(AdminAuditLog).where(AdminAuditLog.action == "retry_failed_jobs")
                )
            ).scalars().all()
            assert len(logs) >= 1
    finally:
        delete_users(owner.id)
