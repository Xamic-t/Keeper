"""Day 10 定向测试：AI 抽取脱敏反馈回写、簇级负反馈递进降权、农历节令加权与 M4 硬闸门。"""

from datetime import date

import pytest
from sqlalchemy import select

from app.models.fact import Fact
from app.models.input import RawInput
from app.models.log import ExtractionLog
from app.services import confirm as confirm_service
from app.services import person as person_service
from app.services import preference_inference as pref_service
from tests.conftest import Account, rls_session


@pytest.mark.asyncio
async def test_extraction_feedback_writeback_is_anonymized_and_tracks_diffs(
    single_user: Account,
) -> None:
    """确认/驳回/行内修改分类与层级时脱敏回写 extraction_logs，绝不落原文与人名。"""
    secret_name = "绝密大客户张三"
    secret_fact_text = "张三在陆家嘴买了两套私密别墅"

    async with rls_session(single_user.id) as session:
        summary = await person_service.create_person(
            session, single_user.id, nickname=secret_name, roles=["customer"]
        )
        pid = summary.person.id or 0
        raw = RawInput(
            user_id=single_user.id, person_id=pid, kind="text", raw_text=secret_fact_text
        )
        session.add(raw)
        await session.flush()

        log = ExtractionLog(
            user_id=single_user.id,
            raw_input_id=raw.id,
            model_name="test-model",
            prompt_version="v5",
            raw_output={},
            latency_ms=120,
        )
        session.add(log)

        f1 = Fact(
            user_id=single_user.id,
            person_id=pid,
            content=secret_fact_text,
            category="situation",
            layer="behavior",
            confidence=0.85,
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        f2 = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="不准确的一条猜测",
            category="mood",
            layer="attitude",
            confidence=0.75,
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        f3 = Fact(
            user_id=single_user.id,
            person_id=pid,
            content="喜欢喝正山小种",
            category="preference",
            layer="attitude",
            confidence=0.90,
            source_type="text",
            source_id=raw.id,
            status="pending",
        )
        session.add_all([f1, f2, f3])
        await session.commit()

        # 1. 行内修改分类 + 层级后确认 f1
        await confirm_service.reassign_fact(
            session,
            f1.id or 0,
            single_user.id,
            category="permanent",
            layer="meta",
        )
        # 2. 驳回 f2
        await confirm_service.reject_fact(session, f2.id or 0)
        # 3. 批量确认 f3
        await confirm_service.batch_confirm(session, [f3.id or 0], single_user.id)

        updated_log = (
            await session.execute(select(ExtractionLog).where(ExtractionLog.id == log.id))
        ).scalar_one()
        edits = updated_log.user_edits or {}
        assert edits["counts"]["edited"] == 1
        assert edits["counts"]["rejected"] == 1
        assert edits["counts"]["confirmed"] == 1
        assert {"from": "situation", "to": "permanent"} in edits["category_diffs"]
        assert {"from": "behavior", "to": "meta"} in edits["layer_diffs"]
        # 隐私断言：严禁写入原文或人名
        serialized = str(edits)
        assert secret_name not in serialized
        assert "陆家嘴" not in serialized
        assert "正山小种" not in serialized


def test_cluster_negative_feedback_progressive_demotion() -> None:
    """同主题/簇被连续忽略 2 次降 0.08、3 次降 0.15，且不误伤其他品类。"""
    candidates = [
        {
            "label": "白茶无火香薰",
            "reason": "居家香氛氛围",
            "cluster_summary": "香氛偏好",
            "confidence": 0.85,
            "is_seasonal": False,
        },
        {
            "label": "福鼎老白茶礼盒",
            "reason": "喜欢清淡品茶",
            "cluster_summary": "品茶偏好",
            "confidence": 0.78,
            "is_seasonal": False,
        },
    ]

    # 忽略 3 次香薰类 → 香薰从 0.85 降 0.15 到 0.70，跌到茶礼 0.78 之后
    out = pref_service.apply_seasonal_and_feedback_adjustments(
        candidates,
        dismissed_labels=["雪松香薰蜡烛", "玫瑰精油扩香", "柑橘香氛喷雾"],
        dismissed_summaries=["香氛偏好"],
        today=date(2026, 7, 10),
    )
    by_label = {item["label"]: item["confidence"] for item in out}
    assert by_label["白茶无火香薰"] == pytest.approx(0.70, abs=0.001)
    assert by_label["福鼎老白茶礼盒"] == pytest.approx(0.78, abs=0.001)
    assert by_label["福鼎老白茶礼盒"] > by_label["白茶无火香薰"]


def test_lunar_festival_proximity_boosts_seasonal_gifts() -> None:
    """临近中秋/春节/端午时，农历真实节令窗口精准加权应季礼赠，非节令期不乱加。"""
    fest_name, kws, boost = pref_service.active_seasonal_context(date(2026, 9, 10))
    assert fest_name == "中秋"
    assert boost == pytest.approx(0.08)
    assert "月饼" in kws

    cands = [
        {"label": "日常保温杯", "reason": "办公实用", "confidence": 0.78, "is_seasonal": False},
        {
            "label": "桂花低糖月饼礼盒",
            "reason": "中秋团圆",
            "confidence": 0.74,
            "is_seasonal": True,
        },
    ]
    out = pref_service.apply_seasonal_and_feedback_adjustments(
        cands, [], today=date(2026, 9, 10)
    )
    by_label = {item["label"]: item["confidence"] for item in out}
    assert by_label["桂花低糖月饼礼盒"] == pytest.approx(0.82, abs=0.001)
    assert by_label["桂花低糖月饼礼盒"] > by_label["日常保温杯"]
