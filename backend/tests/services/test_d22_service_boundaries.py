"""D-22②：两处业务判断从 `api/` 下沉到 service 之后的行为。

- `ingest_service.extraction_targets`：哪些材料要排队抽取
- `assistant_service.run_action_with_budget`：一轮写动作预算

规则本身没变，只是位置变了；这里锁住行为，防止以后又写回路由层。
"""

from app.services import assistant as assistant_service
from app.services import ingest as ingest_service
from app.services import turn_budget
from app.services.ingest import IngestResult


def _result(raw_input_id: int | None, *, duplicate: bool = False, error: str | None = None):
    return IngestResult(
        filename="a.png",
        raw_input_id=raw_input_id,
        status="queued",
        duplicate=duplicate,
        error=error,
    )


def test_extraction_targets_filters_duplicates_and_errors() -> None:
    results = [
        _result(1),
        _result(2, duplicate=True),          # 重复：不再抽
        _result(None),                        # 没落库
        _result(3, error="存盘失败"),          # 有错
    ]
    assert ingest_service.extraction_targets(results) == [1]


def test_extraction_targets_keeps_order() -> None:
    results = [_result(5), _result(6), _result(7)]
    assert ingest_service.extraction_targets(results) == [5, 6, 7]


async def test_run_action_with_budget_blocks_after_three(single_user) -> None:
    """一轮第 4 个写动作被拒，且 reason 是给人/模型看的人话。"""
    turn_budget.register(single_user.id, "run-d22")
    try:
        for _ in range(3):
            assert turn_budget.consume(single_user.id)[0] is True

        # 预算已用尽：service 直接返回 ok=False，不去执行
        result = await assistant_service.run_action_with_budget(
            None,  # 预算耗尽时不会碰 session
            single_user.id,
            {"type": "create_todo", "title": "不该被执行"},
        )
        assert result.ok is False
        assert "上限" in result.summary
        assert result.reason
    finally:
        turn_budget.close(single_user.id, "run-d22")
