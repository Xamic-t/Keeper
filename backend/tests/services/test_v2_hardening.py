"""V2 评审整改的纯逻辑回归（docs/40 H2 / H3 / L4 / M2 / M6 / M7）。

不碰真库：这里钉住的是进程内缓存、配置校验、向量 wire format、
以及重建脚本的「不配 key 就别删我向量」短路。
"""

import importlib.util
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.models.vector import VectorType
from app.services import idempotency, turn_budget

# ── H3 / L4：幂等键与 per-key 异步锁 ────────────────────────


def test_make_key_normalizes_numbers() -> None:
    """`1` / `1.0` 是同一个参数，不能算出两个键各写一次库。"""
    assert idempotency.make_key(7, "", "create_ledger", {"amount": 1}) == idempotency.make_key(
        7, "", "create_ledger", {"amount": 1.0}
    )


def test_make_key_does_not_normalize_strings() -> None:
    """标题 "1" 和金额 1 是两回事，混起来会把两件事误判成同一件而漏建。"""
    assert idempotency.make_key(7, "", "create_todo", {"title": "1"}) != idempotency.make_key(
        7, "", "create_todo", {"title": 1}
    )


def test_make_key_pipe_in_text_cannot_collide() -> None:
    """用户原话里带 `|` 也构造不出和别人一样的键（原来是裸拼字符串）。"""
    a = idempotency.make_key(7, "给|王姐|寄样品", "create_todo", {"title": "x"})
    b = idempotency.make_key(7, "给", "create_todo", {"title": "王姐|寄样品|x"})
    assert a != b


def test_make_key_varies_by_user_and_text() -> None:
    base = idempotency.make_key(7, "同一句", "create_todo", {"title": "x"})
    assert base != idempotency.make_key(8, "同一句", "create_todo", {"title": "x"})
    assert base != idempotency.make_key(7, "另一句", "create_todo", {"title": "x"})


def test_lock_for_is_per_key_and_clear_resets() -> None:
    idempotency.clear()
    a = idempotency.lock_for("k1")
    assert idempotency.lock_for("k1") is a, "同一个键必须拿到同一把锁，否则串行化失效"
    assert idempotency.lock_for("k2") is not a
    idempotency.clear()
    assert idempotency.lock_for("k1") is not a


# ── H2：一轮动作预算 ───────────────────────────────────────


def test_turn_budget_requires_active_turn() -> None:
    turn_budget.clear()
    allowed, reason = turn_budget.consume(101)
    assert allowed is False
    assert "不属于任何一轮" in reason


def test_turn_budget_caps_at_three_and_closes() -> None:
    turn_budget.clear()
    turn_budget.register(101, "run-1")
    assert [turn_budget.consume(101)[0] for _ in range(3)] == [True, True, True]
    allowed, reason = turn_budget.consume(101)
    assert allowed is False and "最多" in reason
    turn_budget.close(101, "run-1")
    assert turn_budget.consume(101)[0] is False


def test_turn_budget_new_run_resets_count() -> None:
    turn_budget.clear()
    turn_budget.register(101, "run-1")
    for _ in range(3):
        turn_budget.consume(101)
    turn_budget.close(101, "run-1")
    turn_budget.register(101, "run-2")
    assert turn_budget.consume(101)[0] is True
    turn_budget.close(101, "run-2")
    turn_budget.clear()


# ── M7：VectorType 校验 ────────────────────────────────────


def test_vector_type_rejects_wrong_dimension() -> None:
    with pytest.raises(ValueError, match="维度"):
        VectorType(1024)._encode([0.1, 0.2])


def test_vector_type_rejects_nan_and_inf() -> None:
    with pytest.raises(ValueError, match="NaN|inf|有限"):
        VectorType(1024)._encode([float("nan")] * 1024)
    with pytest.raises(ValueError, match="NaN|inf|有限"):
        VectorType(1024)._encode([float("inf")] * 1024)


def test_vector_type_accepts_valid_and_roundtrips() -> None:
    vector_type = VectorType(1024)
    encoded = vector_type._encode([0.1] * 1024)
    assert encoded is not None and encoded.startswith("[")
    assert vector_type._encode(None) is None
    processor = vector_type.result_processor(None, None)
    assert processor is not None
    decoded = processor(encoded)
    assert isinstance(decoded, list) and len(decoded) == 1024


def test_vector_type_rejects_garbage_string() -> None:
    with pytest.raises(ValueError):
        VectorType(1024)._encode("not a vector")


# ── M6：配置校验 ───────────────────────────────────────────


def test_embedding_dim_is_pinned_to_1024() -> None:
    with pytest.raises(ValidationError, match="1024"):
        Settings.model_validate({"embedding_dim": 512})


def test_budget_fields_have_bounds() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"assistant_max_tokens": 0})
    with pytest.raises(ValidationError):
        Settings.model_validate({"assistant_budget_s": 0})
    with pytest.raises(ValidationError):
        Settings.model_validate({"assistant_budget_s": 999})


# ── M2：reindex 不配 key 时先拒绝，别删掉已有向量 ───────────


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, statement):
        class _Rows:
            def all(self):
                return [(1, "u1")]

        return _Rows()


def _load_reindex():
    path = Path(__file__).resolve().parents[2] / "scripts" / "reindex.py"
    spec = importlib.util.spec_from_file_location("keeper_reindex_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_reindex_refuses_without_embedding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load_reindex()
    monkeypatch.setattr(sys, "argv", ["reindex.py"])
    monkeypatch.setattr(module.embedding, "available", lambda: False)
    monkeypatch.setattr(module, "SessionLocal", lambda: _FakeSession())
    called: list[int] = []

    async def fake_reindex_user(user_id: int):
        called.append(user_id)
        return (0, 0)

    monkeypatch.setattr(module, "_reindex_user", fake_reindex_user)

    await module.main()

    assert called == [], "没 key 时不许走到重建，否则已有向量会被不可逆清掉"
    assert "不可逆丢失" in capsys.readouterr().out


async def test_reindex_force_allows_rebuild(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load_reindex()
    monkeypatch.setattr(sys, "argv", ["reindex.py", "--force"])
    monkeypatch.setattr(module.embedding, "available", lambda: False)
    monkeypatch.setattr(module, "SessionLocal", lambda: _FakeSession())
    called: list[int] = []

    async def fake_reindex_user(user_id: int):
        called.append(user_id)
        return (1, 2)

    monkeypatch.setattr(module, "_reindex_user", fake_reindex_user)

    await module.main()

    assert called == [1]
    assert "--force" in capsys.readouterr().out
