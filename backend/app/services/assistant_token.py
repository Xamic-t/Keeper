"""给 Harness 子进程用的**用户级签名令牌**。

为什么需要它：Harness 调主服务 `/api/assistant/*` 时必须"以当前登录用户的身份"调。
早期用一个全局 `ASSISTANT_TOKEN` 冒充 owner（由 `ASSISTANT_USERNAME` 指定），
多用户下就是越权——tester 让助理建待办，结果建到 Admin 名下。
2026-11-06 V2 评审（docs/40 H1）删掉了那条旁路，这里成了**唯一**认证方式。

**实际签发节奏（2026-11-06 校正）**：`services/harness.py::_env` 在孵化常驻子进程时
按进程签一个，`ttl_s=_TOKEN_TTL_S`（7200 秒 / 2 小时）；进程每 90 分钟强制重启换令牌。
不是「每轮签一个 3 分钟令牌」——`DEFAULT_TTL_S=180` 只是 `issue()` 的默认值，
主流程不用它（测试里直接调 `issue(42)` 会用到）。

格式：`v1.<user_id>.<exp>.<hmac32>`。签名用 SECRET_KEY，不落库、不查表、不落盘、不写日志。
"""

import hashlib
import hmac
import time

from app.config import settings

# 一轮对话最长多久。给 3 分钟：模型慢 + 工具多跳时留余量，又不会长期有效
DEFAULT_TTL_S = 180
_PREFIX = "v1"


def _sign(payload: str) -> str:
    key = settings.secret_key.get_secret_value().encode()
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()[:32]


def issue(user_id: int, ttl_s: int = DEFAULT_TTL_S) -> str:
    """签一个绑定 user_id 的短令牌。"""
    expires_at = int(time.time()) + ttl_s
    payload = f"{_PREFIX}.{user_id}.{expires_at}"
    return f"{payload}.{_sign(payload)}"


def verify(token: str) -> int | None:
    """校验并返回 user_id。任何一处不对都返回 None（不区分原因，防探测）。"""
    parts = (token or "").split(".")
    if len(parts) != 4 or parts[0] != _PREFIX:
        return None
    try:
        user_id = int(parts[1])
        expires_at = int(parts[2])
    except ValueError:
        return None
    if expires_at < int(time.time()):
        return None
    payload = f"{parts[0]}.{parts[1]}.{parts[2]}"
    if not hmac.compare_digest(parts[3], _sign(payload)):
        return None
    return user_id
