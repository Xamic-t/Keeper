"""登录与注册限流：每 IP 每分钟最多 N 次尝试（v1.5.0 Day 13 升级 Postgres 持久化兜底）。

设计权衡：
  · 同步接口 `check()` / `reset()` 保留进程内滑动窗口（供纯单测或 DB 不可用兜底）。
  · 异步接口 `check_persistent()` / `reset_persistent()` 走 `rate_limit_buckets` 表，
    确保容器重启或发版瞬间不丢失活跃防爆破窗口，且单次认证失败事务回滚不影响限流计数。
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from app.config import settings
from app.db import SessionLocal
from app.models.rate_limit import RateLimitBucket

logger = logging.getLogger(__name__)

# 每多少次 check 顺手扫一遍死 key
_SWEEP_EVERY = 64


class RateLimiter:
    """滑动窗口计数 + PostgreSQL 持久化兜底。"""

    def __init__(self, limit: int, window_seconds: int = 60, *, namespace: str = "login") -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.namespace = namespace
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._checks = 0

    def _bucket_key(self, key: str) -> str:
        return f"{self.namespace}:{key}"[:128]

    def check(self, key: str) -> tuple[bool, int]:
        """进程内滑动窗口校验，返回 (是否放行, 还要等多少秒)。"""
        now = time.monotonic()

        self._checks += 1
        if self._checks % _SWEEP_EVERY == 0:
            self._sweep(now)

        window = self._hits[key]
        while window and now - window[0] > self.window_seconds:
            window.popleft()

        if len(window) >= self.limit:
            retry_after = int(self.window_seconds - (now - window[0])) + 1
            return False, max(retry_after, 1)

        window.append(now)
        return True, 0

    async def check_persistent(self, key: str) -> tuple[bool, int]:
        """Postgres 持久化窗口校验（独立短事务，不受主请求 401 回滚影响；异常时回退内存）。"""
        bkey = self._bucket_key(key)
        now = datetime.now(UTC)
        cutoff = now - timedelta(seconds=self.window_seconds)

        try:
            async with SessionLocal() as session:
                row = (
                    await session.execute(
                        select(RateLimitBucket)
                        .where(RateLimitBucket.bucket_key == bkey)
                        .with_for_update()
                    )
                ).scalar_one_or_none()

                if row is None:
                    session.add(
                        RateLimitBucket(bucket_key=bkey, attempts=1, window_started_at=now)
                    )
                    await session.commit()
                    return True, 0

                if row.window_started_at <= cutoff:
                    row.attempts = 1
                    row.window_started_at = now
                    session.add(row)
                    await session.commit()
                    return True, 0

                if row.attempts >= self.limit:
                    elapsed = (now - row.window_started_at).total_seconds()
                    retry_after = max(1, int(self.window_seconds - elapsed) + 1)
                    await session.commit()
                    return False, retry_after

                row.attempts += 1
                session.add(row)
                await session.commit()
                return True, 0
        except Exception as exc:  # noqa: BLE001 — 库短暂异常时退回内存限流，不让登录页 500
            logger.warning("persistent ratelimit fallback error=%s", type(exc).__name__)
            return self.check(key)

    async def reset_persistent(self, key: str) -> None:
        """登录/注册成功后清除该 IP 的持久化与内存限流计数。"""
        self.reset(key)
        bkey = self._bucket_key(key)
        try:
            async with SessionLocal() as session:
                await session.execute(
                    delete(RateLimitBucket).where(RateLimitBucket.bucket_key == bkey)
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("persistent ratelimit reset error=%s", type(exc).__name__)

    def _sweep(self, now: float) -> None:
        """删掉已经滑出窗口的空 key。"""
        dead = [
            key
            for key, window in self._hits.items()
            if not window or now - window[-1] > self.window_seconds
        ]
        for key in dead:
            del self._hits[key]

    def reset(self, key: str) -> None:
        """登录成功后清掉内存计数。"""
        self._hits.pop(key, None)

    def clear(self) -> None:
        """清空全部内存计数（测试用）。"""
        self._hits.clear()
        self._checks = 0

    @property
    def size(self) -> int:
        """当前占用的内存 key 数量（测试与监控用）。"""
        return len(self._hits)


login_limiter = RateLimiter(limit=settings.login_rate_limit, window_seconds=60, namespace="login")
