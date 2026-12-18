"""Day 13 定向测试：登录/注册 IP 限流持久化（模拟进程重启不丢窗口 + 成功后重置）。"""

import uuid

import pytest

from app.core.ratelimit import RateLimiter


@pytest.mark.asyncio
async def test_persistent_rate_limiter_survives_process_restart_and_resets() -> None:
    """同一个 IP 在新实例（模拟进程重启）中仍延续限流计数，达到上限后拦截，重置后放行。"""
    test_ip = f"198.51.100.{uuid.uuid4().int % 200 + 1}"
    ns = f"test-{uuid.uuid4().hex[:6]}"

    limiter_before = RateLimiter(limit=3, window_seconds=60, namespace=ns)
    assert (await limiter_before.check_persistent(test_ip))[0] is True
    assert (await limiter_before.check_persistent(test_ip))[0] is True

    # 模拟服务重启：全新的 RateLimiter 实例（内存 _hits 为空）
    limiter_after_restart = RateLimiter(limit=3, window_seconds=60, namespace=ns)
    assert limiter_after_restart.size == 0
    assert (await limiter_after_restart.check_persistent(test_ip))[0] is True

    # 第 4 次尝试必须被持久化计数拦住
    allowed, retry_after = await limiter_after_restart.check_persistent(test_ip)
    assert allowed is False
    assert retry_after >= 1

    # 登录成功后重置持久化与内存桶，恢复放行
    await limiter_after_restart.reset_persistent(test_ip)
    assert (await limiter_after_restart.check_persistent(test_ip))[0] is True
    await limiter_after_restart.reset_persistent(test_ip)
