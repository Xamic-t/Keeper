"""写操作幂等：10 分钟里同一个「用户 + 原话 + 动作 + 参数」只落一次库。

对应 `docs/37` T4、`docs/38` 零输入批次。

**为什么是进程内缓存，不是数据库表 / Redis**
  · 幂等窗口只有 10 分钟，进程重启本来就该失效（重启后重发不该被拦）
  · 不新建表、不引中间件，部署拓扑零变化
  · 代价：**只在单进程内有效**。V1 是单 uvicorn worker（见 ARCHITECTURE 19.7.12），
    够用；哪天开多 worker / 多机，必须换成共享存储（Postgres 表或 Redis），
    否则同一个用户的两次请求落到不同进程会各建一条。

命中缓存时返回第一次的结果，由调用方在 summary 里点明「未重复创建」，
让用户知道不是没听见，而是刚刚已经记过了。
"""

import hashlib
import json
import threading
import time
from typing import Any

# 10 分钟窗口（docs/37 T4）
_WINDOW_S = 600.0
# 内存上限。正常用量远远到不了，纯粹防止异常流量把进程撑爆
_MAX_ENTRIES = 2000

_lock = threading.Lock()
_seen: dict[str, tuple[float, dict[str, Any]]] = {}


def make_key(user_id: int, text: str, tool: str, args: dict[str, Any]) -> str:
    """键 = 用户 + 原话 + 动作类型 + 规范化参数。

    参数用 sort_keys 的 JSON 规范化，避免模型把 `{a:1,b:2}` 和 `{b:2,a:1}`
    当成两次不同请求。Harness 工具路径拿不到用户原话，text 传空串
    （见 `conversation.run_single_action`），键退化成「用户 + 动作 + 参数」。
    """
    canonical = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    raw = f"{user_id}|{text}|{tool}|{canonical}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _prune(now: float) -> None:
    """删过期的；仍超上限就按时间丢掉最老的一半。调用方必须持锁。"""
    expired = [key for key, (ts, _value) in _seen.items() if now - ts >= _WINDOW_S]
    for key in expired:
        del _seen[key]
    if len(_seen) > _MAX_ENTRIES:
        oldest = sorted(_seen, key=lambda key: _seen[key][0])[: len(_seen) // 2]
        for key in oldest:
            del _seen[key]


def get(key: str) -> dict[str, Any] | None:
    """命中返回第一次结果的副本；过期或没有返回 None。"""
    now = time.monotonic()
    with _lock:
        _prune(now)
        entry = _seen.get(key)
        return dict(entry[1]) if entry is not None else None


def put(key: str, value: dict[str, Any]) -> None:
    """只由调用方在动作**成功**后调用：失败要留给用户改一句话重试。"""
    now = time.monotonic()
    with _lock:
        _prune(now)
        _seen[key] = (now, dict(value))


def clear() -> None:
    """测试用：清空，避免用例之间互相串。"""
    with _lock:
        _seen.clear()
